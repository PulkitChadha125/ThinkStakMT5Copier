"""
TradeTwin MT5 Copier — Flask backend v1 (CSV storage).

Master EA: POST /trade-event
Client EA: GET /client-actions/<login>, POST /client-actions/confirm
"""

import json
import logging
import sys
from typing import Any, Dict, List, Optional, Tuple

from flask import Flask, jsonify, redirect, render_template, request, url_for

import storage
import services

# -----------------------------------------------------------------------------
# App
# -----------------------------------------------------------------------------
app = Flask(__name__, template_folder="templates", static_folder="static")

logger = logging.getLogger(__name__)

EXPECTED_TRADE_FIELDS: Tuple[str, ...] = (
    "event",
    "account_login",
    "account_name",
    "server",
    "ticket",
    "symbol",
    "position_type",
    "volume",
    "open_price",
    "sl",
    "tp",
    "magic",
    "comment",
)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )


def get_client_ip() -> str:
    return services.get_client_ip_from_request(request)


def find_missing_expected_fields(data: Dict[str, Any]) -> List[str]:
    return [name for name in EXPECTED_TRADE_FIELDS if name not in data]


def format_trade_event_for_log(
    data: Dict[str, Any],
    raw_json_pretty: str,
    client_ip: str,
    missing_fields: List[str],
) -> str:
    def field(key: str) -> str:
        val = data.get(key)
        if val is None:
            return "N/A"
        return str(val)

    if missing_fields:
        missing_line = "  Missing expected fields (still accepted): " + ", ".join(missing_fields)
    else:
        missing_line = "  Missing expected fields: none"

    lines = [
        "",
        "=" * 72,
        "  MT5 TRADE EVENT (master)",
        "=" * 72,
        f"  Client IP:      {client_ip}",
        missing_line,
        "-" * 72,
        f"  Event:          {field('event')}",
        f"  Account login:  {field('account_login')}",
        f"  Account name:   {field('account_name')}",
        f"  Server:         {field('server')}",
        f"  Ticket:         {field('ticket')}",
        f"  Symbol:         {field('symbol')}",
        f"  Position type:  {field('position_type')}",
        f"  Volume:         {field('volume')}",
        f"  Open price:     {field('open_price')}",
        f"  SL:             {field('sl')}",
        f"  TP:             {field('tp')}",
        f"  Magic:          {field('magic')}",
        f"  Comment:        {field('comment')}",
        "-" * 72,
        "  Raw JSON payload:",
        raw_json_pretty,
        "=" * 72,
        "",
    ]
    return "\n".join(lines)


@app.before_request
def log_request_start() -> None:
    logger.info(
        "Request started | %s %s | client_ip=%s",
        request.method,
        request.path,
        get_client_ip(),
    )


# --- Dashboard & pages ---


@app.get("/")
def home():
    return redirect(url_for("dashboard"), code=302)


@app.get("/dashboard")
def dashboard():
    storage.init_csv_files_if_missing()
    stats = services.dashboard_stats()
    message = request.args.get("msg")
    return render_template("dashboard.html", stats=stats, message=message)


@app.post("/data/clear-logs")
def clear_logs():
    """
    Reset trades_master, action_queue, ticket_map, and action_log CSVs (empty tables).
    Registered clients are not removed.
    """
    storage.init_csv_files_if_missing()
    storage.clear_log_csv_files()
    logger.warning(
        "All log CSVs cleared from UI | client_ip=%s",
        get_client_ip(),
    )
    return redirect(
        url_for(
            "dashboard",
            msg="Log CSVs cleared: master events, action queue, ticket map, and action log. Clients unchanged.",
        ),
        code=303,
    )


@app.get("/trades")
def page_trades():
    storage.init_csv_files_if_missing()
    rows = services.get_master_events_newest_first()
    return render_template("trades.html", rows=rows)


@app.get("/actions")
def page_actions():
    storage.init_csv_files_if_missing()
    raw = (request.args.get("status") or "all").strip().lower()
    filt: Optional[str] = None
    filter_status = "all"
    if raw == "pending":
        filt = "PENDING"
        filter_status = "pending"
    elif raw == "success":
        filt = "SUCCESS"
        filter_status = "success"
    elif raw == "failed":
        filt = "FAILED"
        filter_status = "failed"
    rows = services.get_actions_newest_first(filt)
    return render_template("actions.html", rows=rows, filter_status=filter_status)


@app.get("/mappings")
def page_mappings():
    storage.init_csv_files_if_missing()
    rows = services.get_ticket_mappings_newest_first()
    return render_template("mappings.html", rows=rows)


@app.get("/clients.json")
def clients_json():
    """All registered clients as JSON (for scripts)."""
    storage.init_csv_files_if_missing()
    return jsonify(success=True, clients=services.get_all_clients())


@app.get("/clients")
def page_clients():
    storage.init_csv_files_if_missing()
    clients = services.get_all_clients()
    message = request.args.get("msg")
    return render_template("clients.html", clients=clients, message=message)


@app.get("/master-ticket/<path:master_ticket>")
def page_master_ticket(master_ticket: str):
    storage.init_csv_files_if_missing()
    detail = services.build_master_ticket_detail(master_ticket)
    return render_template("master_ticket.html", detail=detail)


# --- Client registry API + forms ---


@app.post("/clients/register")
def clients_register():
    storage.init_csv_files_if_missing()
    if request.is_json or (request.content_type and "application/json" in request.content_type):
        body = request.get_json(silent=True) or {}
        ok, msg = services.register_client(
            str(body.get("client_account_login", "")),
            str(body.get("client_name", "")),
            str(body.get("symbol_suffix", "")),
            str(body.get("lot_multiplier", "1")),
        )
        return jsonify(success=ok, message=msg), (200 if ok else 400)

    ok, msg = services.register_client(
        request.form.get("client_account_login", ""),
        request.form.get("client_name", ""),
        request.form.get("symbol_suffix", ""),
        request.form.get("lot_multiplier", "1"),
    )
    return redirect(url_for("page_clients", msg=msg))


@app.post("/clients/toggle")
def clients_toggle():
    storage.init_csv_files_if_missing()
    if request.is_json or (request.content_type and "application/json" in request.content_type):
        body = request.get_json(silent=True) or {}
        active_raw = body.get("is_active", True)
        is_active = active_raw in (True, 1, "1", "true", "True")
        ok, msg = services.toggle_client(str(body.get("client_account_login", "")), is_active)
        return jsonify(success=ok, message=msg), (200 if ok else 400)

    is_active = request.form.get("is_active", "1") == "1"
    ok, msg = services.toggle_client(request.form.get("client_account_login", ""), is_active)
    return redirect(url_for("page_clients", msg=msg))


# --- Client EA polling ---


@app.get("/client-actions/<client_account_login>")
def client_actions_poll(client_account_login: str):
    storage.init_csv_files_if_missing()
    row = services.poll_next_action_for_client(client_account_login)
    if not row:
        return jsonify(success=True, action=None, message="no pending action")
    return jsonify(success=True, action=services.action_to_poll_json(row))


@app.post("/client-actions/confirm")
def client_actions_confirm():
    storage.init_csv_files_if_missing()
    data, raw, err = services.parse_json_body(request)
    if err:
        logger.warning("Bad confirm JSON | %s | %r", err, raw[:300])
        return jsonify(success=False, message=err), 400
    ok, msg = services.confirm_client_action(data)
    if not ok:
        return jsonify(success=False, message=msg), 400
    return jsonify(success=True, message="action confirmation stored")


# --- Master ---


@app.get("/health")
def health():
    return jsonify(success=True, message="server is running")


@app.post("/trade-event")
def trade_event():
    storage.init_csv_files_if_missing()
    client_ip = get_client_ip()
    data, raw_body, err = services.parse_json_body(request)

    if err is not None:
        logger.warning(
            "Bad /trade-event | client_ip=%s | %s | body preview: %r",
            client_ip,
            err,
            raw_body[:500],
        )
        return jsonify(success=False, message=err), 400

    missing = find_missing_expected_fields(data)
    if missing:
        logger.warning(
            "Master event missing fields | client_ip=%s | missing=%s",
            client_ip,
            ", ".join(missing),
        )

    try:
        raw_pretty = json.dumps(data, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        raw_pretty = raw_body

    logger.info("%s", format_trade_event_for_log(data, raw_pretty, client_ip, missing))

    summary = services.process_master_trade_event(data)

    event_name = data.get("event")
    ticket_val = data.get("ticket")
    return jsonify(
        success=True,
        message="trade event received",
        event="" if event_name is None else str(event_name),
        ticket="" if ticket_val is None else str(ticket_val),
        event_id=summary.get("event_id"),
        normalized_event=summary.get("normalized_event"),
        actions_queued=len(summary.get("actions_created") or []),
    )


@app.get("/trades.json")
def trades_master_json():
    """Debug: master events as JSON."""
    storage.init_csv_files_if_missing()
    rows = services.get_master_events_newest_first()
    return jsonify(success=True, count=len(rows), trades=rows)


def main() -> None:
    setup_logging()
    storage.init_csv_files_if_missing()
    logger.info("TradeTwin copier starting | data_dir=%s", storage.DATA_DIR)
    app.run(host="0.0.0.0", port=8000, debug=True)


if __name__ == "__main__":
    main()
