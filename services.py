"""
Business logic: master events, client polling, confirmations, dashboard stats.

Kept plain functions for a beginner-friendly codebase.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Set, Tuple

import storage
from models import (
    ACTION_QUEUE_FIELDS,
    CLIENTS_FIELDS,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_SUCCESS,
    TICKET_MAP_FIELDS,
    TRADES_MASTER_FIELDS,
    normalize_master_event,
    row_to_strings,
)

logger = logging.getLogger(__name__)


def get_client_ip_from_request(request) -> str:
    forwarded = request.headers.get("X-Forwarded-For")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def parse_json_body(request) -> Tuple[Optional[Dict[str, Any]], str, Optional[str]]:
    raw = request.get_data(as_text=True)
    if raw is None or not raw.strip():
        return None, raw or "", "Request body is empty"
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        return None, raw, f"Invalid JSON: {exc}"
    if not isinstance(data, dict):
        return None, raw, "JSON must be an object at the root (not a list or string)"
    return data, raw, None


# --- clients ---


def _truthy_active(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes", "active")


def get_all_clients() -> List[Dict[str, str]]:
    return storage.read_csv_safe(storage.CLIENTS_CSV, CLIENTS_FIELDS)


def get_active_clients() -> List[Dict[str, str]]:
    return [r for r in get_all_clients() if _truthy_active(r.get("is_active", ""))]


def register_client(
    client_account_login: str,
    client_name: str,
    symbol_suffix: str = "",
    lot_multiplier: str = "1",
) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        login = str(client_account_login).strip()
        if not login:
            return False, "client_account_login is required"
        name = (client_name or "").strip() or login
        try:
            float(lot_multiplier or "1")
        except ValueError:
            return False, "lot_multiplier must be a number"
        for r in get_all_clients():
            if r["client_account_login"] == login:
                return False, "client already registered"
        row = {
            "client_account_login": login,
            "client_name": name,
            "is_active": "1",
            "symbol_suffix": symbol_suffix or "",
            "lot_multiplier": str(lot_multiplier or "1"),
        }
        storage.append_csv_row(storage.CLIENTS_CSV, CLIENTS_FIELDS, row)
        logger.info("Client registered | login=%s name=%s", login, name)
        return True, "registered"

    return storage.with_csv_lock(_run)


def toggle_client(client_account_login: str, is_active: bool) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        login = str(client_account_login).strip()
        rows = get_all_clients()
        found = False
        for r in rows:
            if r["client_account_login"] == login:
                r["is_active"] = "1" if is_active else "0"
                found = True
                break
        if not found:
            return False, "client not found"
        storage.write_csv_all_rows(storage.CLIENTS_CSV, CLIENTS_FIELDS, rows)
        logger.info("Client toggled | login=%s active=%s", login, is_active)
        return True, "updated"

    return storage.with_csv_lock(_run)


# --- ticket map ---


def get_ticket_mappings_for_master_ticket(master_ticket: str) -> List[Dict[str, str]]:
    mt = str(master_ticket).strip()
    out: List[Dict[str, str]] = []
    for r in storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS):
        if r["master_ticket"] == mt:
            out.append(dict(r))
    return out


# --- duplicate protection (per client + pending MODIFY/CLOSE dedupe) ---


def client_has_open_pending_or_success(master_ticket: str, client_account_login: str) -> bool:
    """True if this client already has an OPEN for this master ticket in PENDING or SUCCESS."""
    mt = str(master_ticket).strip()
    cl = str(client_account_login).strip()
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        if r["master_ticket"] != mt or r["client_account_login"] != cl:
            continue
        if r["action_type"].strip().upper() != "OPEN":
            continue
        if r["status"] in (STATUS_PENDING, STATUS_SUCCESS):
            return True
    return False


def _action_body_signature(
    symbol: str,
    volume: str,
    open_price: Any,
    sl: Any,
    tp: Any,
    position_type: Any,
) -> str:
    """Normalize fields so two pending MODIFY/CLOSE rows can be compared."""
    return "|".join(
        str(x).strip()
        for x in (
            symbol or "",
            volume or "",
            "" if open_price is None else str(open_price),
            "" if sl is None else str(sl),
            "" if tp is None else str(tp),
            "" if position_type is None else str(position_type),
        )
    )


def pending_identical_modify_or_close_exists(
    master_ticket: str,
    client_account_login: str,
    action_type: str,
    client_ticket: str,
    signature: str,
) -> bool:
    """
    If a PENDING row already exists with same master/client/type/mapped ticket and same
    price/volume/symbol signature, skip creating another (stops MODIFY/CLOSE spam).
    """
    mt = str(master_ticket).strip()
    cl = str(client_account_login).strip()
    at = action_type.strip().upper()
    ctk = str(client_ticket).strip()
    for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS):
        if r["status"] != STATUS_PENDING:
            continue
        if r["master_ticket"] != mt or r["client_account_login"] != cl:
            continue
        if r["action_type"].strip().upper() != at:
            continue
        if (r.get("client_ticket") or "").strip() != ctk:
            continue
        sig = _action_body_signature(
            r.get("symbol", ""),
            r.get("volume", ""),
            r.get("open_price", ""),
            r.get("sl", ""),
            r.get("tp", ""),
            r.get("position_type", ""),
        )
        if sig == signature:
            return True
    return False


# --- symbol / volume per client ---


def _client_symbol(master_symbol: str, client_row: Dict[str, str]) -> str:
    base = (master_symbol or "").strip()
    suf = (client_row.get("symbol_suffix") or "").strip()
    if not suf:
        return base
    return f"{base}{suf}"


def _client_volume(master_volume: Any, client_row: Dict[str, str]) -> str:
    try:
        mv = float(master_volume)
    except (TypeError, ValueError):
        mv = 0.0
    try:
        mult = float((client_row.get("lot_multiplier") or "1").strip() or "1")
    except ValueError:
        mult = 1.0
    return str(round(mv * mult, 8))


# --- create actions from master event ---


def _append_action_row(
    *,
    master_ticket: str,
    master_event: str,
    client_login: str,
    action_type: str,
    symbol: str,
    position_type: str,
    volume: str,
    open_price: Any,
    sl: Any,
    tp: Any,
    magic: Any,
    comment: Any,
    client_ticket: str = "",
) -> str:
    aid = storage.generate_action_id()
    row = {
        "action_id": aid,
        "created_at_utc": storage.utc_now_string(),
        "master_ticket": str(master_ticket).strip(),
        "master_event": master_event,
        "client_account_login": str(client_login).strip(),
        "action_type": action_type,
        "symbol": symbol,
        "position_type": str(position_type or ""),
        "volume": volume,
        "open_price": "" if open_price is None else str(open_price),
        "sl": "" if sl is None else str(sl),
        "tp": "" if tp is None else str(tp),
        "magic": "" if magic is None else str(magic),
        "comment": "" if comment is None else str(comment),
        "status": STATUS_PENDING,
        "sent_at_utc": "",
        "confirmed_at_utc": "",
        "client_ticket": client_ticket,
        "message": "",
    }
    storage.append_csv_row(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS, row)
    return aid


def create_open_broadcast(master_payload: Dict[str, Any]) -> List[str]:
    """One OPEN action per active client (skips clients that already have OPEN PENDING/SUCCESS)."""
    mt = str(master_payload.get("ticket", "")).strip()
    ids: List[str] = []
    for c in get_active_clients():
        cl = c["client_account_login"]
        if client_has_open_pending_or_success(mt, cl):
            logger.info(
                "Skip duplicate OPEN | master_ticket=%s client=%s (OPEN already pending or success)",
                mt,
                cl,
            )
            continue
        sym = _client_symbol(str(master_payload.get("symbol", "")), c)
        vol = _client_volume(master_payload.get("volume"), c)
        aid = _append_action_row(
            master_ticket=mt,
            master_event="OPEN",
            client_login=cl,
            action_type="OPEN",
            symbol=sym,
            position_type=master_payload.get("position_type"),
            volume=vol,
            open_price=master_payload.get("open_price"),
            sl=master_payload.get("sl"),
            tp=master_payload.get("tp"),
            magic=master_payload.get("magic"),
            comment=master_payload.get("comment"),
            client_ticket="",
        )
        ids.append(aid)
    return ids


def create_modify_or_close_actions(
    master_payload: Dict[str, Any],
    action_type: str,
) -> List[str]:
    """MODIFY or CLOSE for each mapped client ticket."""
    mt = str(master_payload.get("ticket", "")).strip()
    mappings = get_ticket_mappings_for_master_ticket(mt)
    if not mappings:
        logger.warning("No ticket mappings for master_ticket=%s | action=%s", mt, action_type)
        return []
    ids: List[str] = []
    clients = {r["client_account_login"]: r for r in get_all_clients()}
    for m in mappings:
        cl = m["client_account_login"]
        ctk = m["client_ticket"]
        client_row = clients.get(cl, {})
        sym = _client_symbol(str(master_payload.get("symbol", m.get("symbol", ""))), client_row)
        vol = _client_volume(master_payload.get("volume"), client_row)
        pos = master_payload.get("position_type", m.get("position_type", ""))
        sig = _action_body_signature(
            sym,
            vol,
            master_payload.get("open_price"),
            master_payload.get("sl"),
            master_payload.get("tp"),
            pos,
        )
        if pending_identical_modify_or_close_exists(mt, cl, action_type, ctk, sig):
            logger.info(
                "Skip duplicate pending %s | master=%s client=%s (identical params)",
                action_type,
                mt,
                cl,
            )
            continue
        aid = _append_action_row(
            master_ticket=mt,
            master_event=action_type,
            client_login=cl,
            action_type=action_type,
            symbol=sym,
            position_type=pos,
            volume=vol,
            open_price=master_payload.get("open_price"),
            sl=master_payload.get("sl"),
            tp=master_payload.get("tp"),
            magic=master_payload.get("magic"),
            comment=master_payload.get("comment"),
            client_ticket=ctk,
        )
        ids.append(aid)
    return ids


def append_master_trade_row(data: Dict[str, Any], event_id: str) -> None:
    row = row_to_strings(
        {
            "event_id": event_id,
            "received_at_utc": storage.utc_now_string(),
            "event": str(data.get("event", "")),
            "master_account_login": str(data.get("account_login", "")),
            "master_account_name": str(data.get("account_name", "")),
            "master_server": str(data.get("server", "")),
            "master_ticket": str(data.get("ticket", "")),
            "symbol": str(data.get("symbol", "")),
            "position_type": str(data.get("position_type", "")),
            "volume": str(data.get("volume", "")),
            "open_price": str(data.get("open_price", "")),
            "sl": str(data.get("sl", "")),
            "tp": str(data.get("tp", "")),
            "magic": str(data.get("magic", "")),
            "comment": str(data.get("comment", "")),
        },
        TRADES_MASTER_FIELDS,
    )
    storage.append_csv_row(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS, row)


def process_master_trade_event(data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Log master row and enqueue copier actions.
    Returns a small summary for API / logging.
    """

    def _run() -> Dict[str, Any]:
        ev = normalize_master_event(data.get("event"))
        event_id = storage.generate_event_id()
        append_master_trade_row(data, event_id)

        summary: Dict[str, Any] = {
            "event_id": event_id,
            "normalized_event": ev,
            "actions_created": [],
        }

        if ev == "OPEN":
            summary["actions_created"] = create_open_broadcast(data)
        elif ev == "MODIFY":
            summary["actions_created"] = create_modify_or_close_actions(data, "MODIFY")
        elif ev == "CLOSE":
            summary["actions_created"] = create_modify_or_close_actions(data, "CLOSE")
        else:
            logger.warning(
                "Master event not recognized for copier (expected OPEN/MODIFY/CLOSE) | raw=%r",
                data.get("event"),
            )

        return summary

    return storage.with_csv_lock(_run)


# --- client poll ---


def get_oldest_pending_action_for_client(client_account_login: str) -> Optional[Dict[str, str]]:
    login = str(client_account_login).strip()
    rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    pending = [r for r in rows if r["client_account_login"] == login and r["status"] == STATUS_PENDING]
    if not pending:
        return None
    pending.sort(key=lambda r: r.get("created_at_utc", ""))
    return pending[0]


def poll_next_action_for_client(client_account_login: str) -> Optional[Dict[str, str]]:
    """
    Return oldest pending action and set sent_at_utc once (still PENDING until confirm).
    """

    def _run() -> Optional[Dict[str, str]]:
        row = get_oldest_pending_action_for_client(client_account_login)
        if row:
            storage.update_action_sent_at(row["action_id"], row["client_account_login"])
        return row

    return storage.with_csv_lock(_run)


def action_to_poll_json(row: Dict[str, str]) -> Dict[str, Any]:
    mt = row["master_ticket"].strip()
    try:
        master_ticket_out: Any = int(mt) if mt.isdigit() else mt
    except ValueError:
        master_ticket_out = mt
    ctk = (row.get("client_ticket") or "").strip()
    try:
        client_ticket_out: Any = int(ctk) if ctk.isdigit() else (ctk or "")
    except ValueError:
        client_ticket_out = ctk or ""

    return {
        "action_id": row["action_id"],
        "action_type": row["action_type"],
        "master_ticket": master_ticket_out,
        "symbol": row["symbol"],
        "position_type": row["position_type"],
        "volume": _maybe_float_str(row["volume"]),
        "open_price": _maybe_float_str(row["open_price"]),
        "sl": _maybe_float_str(row["sl"]),
        "tp": _maybe_float_str(row["tp"]),
        "magic": _maybe_int_str(row["magic"]),
        "comment": row.get("comment", ""),
        "client_ticket": client_ticket_out,
    }


def _maybe_float_str(s: str) -> Any:
    t = (s or "").strip()
    if t == "":
        return 0.0
    try:
        return float(t)
    except ValueError:
        return t


def _maybe_int_str(s: str) -> Any:
    t = (s or "").strip()
    if t == "":
        return 0
    try:
        return int(float(t))
    except ValueError:
        return t


# --- confirm ---


def confirm_client_action(payload: Dict[str, Any]) -> Tuple[bool, str]:
    def _run() -> Tuple[bool, str]:
        action_id = str(payload.get("action_id", "")).strip()
        login = str(payload.get("client_account_login", "")).strip()
        status = str(payload.get("status", "")).strip().upper()
        msg = str(payload.get("message", "")).strip()
        ctk_raw = payload.get("client_ticket", 0)
        client_ticket = str(ctk_raw).strip() if ctk_raw is not None else ""

        if not action_id or not login:
            return False, "action_id and client_account_login are required"
        if status not in ("SUCCESS", "FAILED"):
            return False, "status must be SUCCESS or FAILED"

        rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
        target: Optional[Dict[str, str]] = None
        for r in rows:
            if r["action_id"] == action_id and r["client_account_login"] == login:
                target = r
                break
        if not target:
            return False, "action not found for this client"

        if target["status"] != STATUS_PENDING:
            return False, "action is no longer pending"

        action_type = target["action_type"].strip().upper()
        master_ticket = target["master_ticket"].strip()

        storage.update_action_status(
            action_id,
            login,
            status=status,
            client_ticket=client_ticket if status == "SUCCESS" else target.get("client_ticket", ""),
            message=msg,
            set_confirmed_now=True,
        )

        # On OPEN success, persist mapping (one row per master+client)
        if action_type == "OPEN" and status == STATUS_SUCCESS and client_ticket and client_ticket != "0":
            sym = target.get("symbol", "")
            pos = target.get("position_type", "")
            if not storage.ticket_map_exists(master_ticket, login):
                storage.append_ticket_map_row(master_ticket, login, client_ticket, sym, pos)

        storage.append_action_log(action_id, login, status, msg)
        logger.info("Action confirmed | id=%s client=%s status=%s", action_id, login, status)
        return True, "action confirmation stored"

    return storage.with_csv_lock(_run)


# --- dashboard / views ---


def count_open_mapped_trades() -> int:
    """
    Mappings from successful OPEN minus pairs that already have a SUCCESS CLOSE
    (same master_ticket + client_account_login).
    """
    maps = storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS)
    actions = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    closed_pairs: Set[Tuple[str, str]] = set()
    for a in actions:
        if a["action_type"].strip().upper() != "CLOSE":
            continue
        if a["status"] != STATUS_SUCCESS:
            continue
        closed_pairs.add((a["master_ticket"].strip(), a["client_account_login"].strip()))
    n = 0
    for m in maps:
        key = (m["master_ticket"].strip(), m["client_account_login"].strip())
        if key not in closed_pairs:
            n += 1
    return n


def dashboard_stats() -> Dict[str, int]:
    clients = get_all_clients()
    active = len(get_active_clients())
    trades = storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
    actions = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    pend = sum(1 for a in actions if a["status"] == STATUS_PENDING)
    ok = sum(1 for a in actions if a["status"] == STATUS_SUCCESS)
    fail = sum(1 for a in actions if a["status"] == STATUS_FAILED)
    return {
        "total_clients": len(clients),
        "active_clients": active,
        "total_master_events": len(trades),
        "pending_actions": pend,
        "successful_actions": ok,
        "failed_actions": fail,
        "total_broadcasts": len(actions),
        "total_placements_success": ok,
        "total_placements_failed": fail,
        "open_mapped_trades": count_open_mapped_trades(),
    }


def get_master_events_newest_first() -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
    rows.sort(key=lambda r: r.get("received_at_utc", ""), reverse=True)
    return rows


def get_actions_newest_first(status_filter: Optional[str] = None) -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS)
    rows.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
    if status_filter and status_filter.upper() != "ALL":
        f = status_filter.upper()
        rows = [r for r in rows if r["status"].upper() == f]
    return rows


def get_ticket_mappings_newest_first() -> List[Dict[str, str]]:
    rows = storage.read_csv_safe(storage.TICKET_MAP_CSV, TICKET_MAP_FIELDS)
    rows.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)
    return rows


def _rollup_client_for_master_ticket(
    client_login: str,
    actions: List[Dict[str, str]],
    map_by_client: Dict[str, Dict[str, str]],
) -> Dict[str, Any]:
    """Build one dashboard row: placement outcome, ticket, pending/success/fail counts."""
    mapped = map_by_client.get(client_login, {})
    mapped_ticket = (mapped.get("client_ticket") or "").strip()

    mine = [a for a in actions if a["client_account_login"] == client_login]
    if not mine:
        if mapped_ticket:
            return {
                "client_account_login": client_login,
                "broadcasted": False,
                "placement_state": "MAPPED",
                "placement_label": "Mapped only (no queue rows for this ticket)",
                "mapped_client_ticket": mapped_ticket,
                "confirmed_client_ticket": "",
                "display_client_ticket": mapped_ticket,
                "pending_count": 0,
                "success_count": 0,
                "failed_count": 0,
                "last_action_id": "",
                "last_action_type": "",
                "last_status": "",
                "last_message": "",
            }
        return {
            "client_account_login": client_login,
            "broadcasted": False,
            "placement_state": "NONE",
            "placement_label": "Not broadcast",
            "mapped_client_ticket": "",
            "confirmed_client_ticket": "",
            "display_client_ticket": "—",
            "pending_count": 0,
            "success_count": 0,
            "failed_count": 0,
            "last_action_id": "",
            "last_action_type": "",
            "last_status": "",
            "last_message": "",
        }

    opens = [a for a in mine if a["action_type"].strip().upper() == "OPEN"]

    open_success = None
    for a in reversed(sorted(opens, key=lambda x: x.get("created_at_utc", ""))):
        if a["status"] == STATUS_SUCCESS:
            open_success = a
            break
    open_pending = any(a["status"] == STATUS_PENDING for a in opens)
    open_failed_any = any(a["status"] == STATUS_FAILED for a in opens)
    ticket_from_open = (open_success.get("client_ticket", "") if open_success else "").strip()

    if open_success:
        placement_state = "SUCCESS"
        placement_label = "Placed successfully"
        display_ticket = ticket_from_open or mapped_ticket
    elif open_pending:
        placement_state = "PENDING"
        placement_label = "OPEN pending (not confirmed yet)"
        display_ticket = mapped_ticket or "—"
    elif open_failed_any and not open_success:
        placement_state = "FAILED"
        placement_label = "OPEN failed (see actions log)"
        display_ticket = "—"
    else:
        placement_state = "OTHER"
        placement_label = "No OPEN row (MODIFY/CLOSE only)"
        display_ticket = mapped_ticket or "—"

    pend_n = sum(1 for a in mine if a["status"] == STATUS_PENDING)
    ok_n = sum(1 for a in mine if a["status"] == STATUS_SUCCESS)
    fail_n = sum(1 for a in mine if a["status"] == STATUS_FAILED)

    last = sorted(mine, key=lambda x: x.get("created_at_utc", ""))[-1] if mine else None

    return {
        "client_account_login": client_login,
        "broadcasted": len(mine) > 0,
        "placement_state": placement_state,
        "placement_label": placement_label,
        "mapped_client_ticket": mapped_ticket,
        "confirmed_client_ticket": ticket_from_open,
        "display_client_ticket": display_ticket if display_ticket else "—",
        "pending_count": pend_n,
        "success_count": ok_n,
        "failed_count": fail_n,
        "last_action_id": last.get("action_id", "") if last else "",
        "last_action_type": last.get("action_type", "") if last else "",
        "last_status": last.get("status", "") if last else "",
        "last_message": (last.get("message", "")[:120] if last else ""),
    }


def build_master_ticket_detail(master_ticket: str) -> Dict[str, Any]:
    mt = str(master_ticket).strip()
    master_rows = [
        r
        for r in storage.read_csv_safe(storage.TRADES_MASTER_CSV, TRADES_MASTER_FIELDS)
        if r["master_ticket"] == mt
    ]
    master_rows.sort(key=lambda r: r.get("received_at_utc", ""), reverse=True)

    actions = [r for r in storage.read_csv_safe(storage.ACTION_QUEUE_CSV, ACTION_QUEUE_FIELDS) if r["master_ticket"] == mt]
    actions.sort(key=lambda r: r.get("created_at_utc", ""), reverse=True)

    mappings = get_ticket_mappings_for_master_ticket(mt)
    map_by_client = {m["client_account_login"]: dict(m) for m in mappings}

    client_logins = set()
    for a in actions:
        client_logins.add(a["client_account_login"])
    for m in mappings:
        client_logins.add(m["client_account_login"])

    per_client = [
        _rollup_client_for_master_ticket(cl, actions, map_by_client)
        for cl in sorted(client_logins)
    ]

    latest_master = master_rows[0] if master_rows else None

    return {
        "master_ticket": mt,
        "latest_master_event": latest_master,
        "master_events": master_rows,
        "actions": actions,
        "mappings": mappings,
        "per_client": per_client,
    }
