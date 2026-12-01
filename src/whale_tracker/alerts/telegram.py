import html
from typing import Any

import httpx

from whale_tracker.config import settings
from whale_tracker.scoring import TickerScore


def format_alert_html(ts: TickerScore) -> str:
    lines = [f"<b>WHALE CONFLUENCE: ${html.escape(ts.ticker)} (Score: {ts.score})</b>", ""]
    for reason in ts.reasons:
        lines.append(f"• {html.escape(reason)}")
    return "\n".join(lines)


def format_pm_arb_html(row: dict[str, Any]) -> str:
    title = html.escape(str(row.get("title") or row.get("event_slug") or ""))
    return (
        f"<b>POLYMARKET ARB [{html.escape(str(row['execution_mode']))}]</b>\n"
        f"{title}\n"
        f"Type: {html.escape(str(row['arb_type']))} ({row['legs']} legs)\n"
        f"Gross/Net Cost: ${row['gross_cost']:.4f} / ${row['net_cost']:.4f}\n"
        f"Net Edge: <b>{row['net_edge_pct']:.2f}%</b> | Depth: ${row['max_usd_capacity']:,.2f}"
    )


def format_pm_whale_html(row: dict[str, Any]) -> str:
    title = html.escape(str(row.get("title") or ""))
    wallet = html.escape(str(row.get("wallet") or "")[:12])
    return (
        f"<b>POLYMARKET {html.escape(str(row['wallet_tag']))}</b>\n"
        f"{title} ({html.escape(str(row.get('outcome') or ''))})\n"
        f"Side: {html.escape(str(row['side']))} @ ${row['price']:.4f} | Notional: <b>${row['notional_usd']:,.2f}</b>\n"
        f"Wallet: <code>{wallet}...</code> | PnL: ${row['wallet_pnl_usd']:,.2f}"
    )


def format_sharp_consensus_html(row: dict[str, Any]) -> str:
    title = html.escape(str(row.get("title") or ""))
    return (
        f"<b>SPORTS SHARP CONSENSUS ({html.escape(str(row.get('sport') or '').upper())})</b>\n"
        f"{title}\n"
        f"Outcome: <b>{html.escape(str(row.get('outcome') or ''))}</b> | "
        f"{row['sharp_wallets']} sharp wallets net long ${row['sharp_usd']:,.0f} @ avg ${row['avg_price']:.3f}\n"
        f"Opposing sharp money: ${row['opposing_usd']:,.0f}"
    )


def format_weather_edge_html(row: dict[str, Any]) -> str:
    return (
        f"<b>WEATHER EDGE: {html.escape(str(row.get('city') or ''))} {html.escape(str(row.get('metric') or ''))} "
        f"{html.escape(str(row.get('target_date') or ''))}</b>\n"
        f"{html.escape(str(row.get('question') or ''))}\n"
        f"Buy <b>{html.escape(str(row['side']))}</b> @ ${row['entry_ask']:.3f} | model YES {row['model_prob_yes'] * 100:.1f}% "
        f"(forecast {row['model_mu']:.1f}±{row['model_sigma']:.1f}°{html.escape(str(row.get('unit') or ''))}, "
        f"station {html.escape(str(row.get('station') or ''))})\n"
        f"Net edge: <b>{row['net_edge'] * 100:.1f}c</b> per share | depth ${row['depth_usd']:,.0f} | unproven model"
    )


def format_kalshi_whale_html(row: dict[str, Any]) -> str:
    kind = "INSTITUTIONAL BLOCK" if row.get("is_block_trade") else "WHALE PRINT"
    return (
        f"<b>KALSHI {kind}: {html.escape(str(row['ticker']))}</b>\n"
        f"Side: {html.escape(str(row['taker_side']))} @ ${row['price']:.4f}\n"
        f"Contracts: {row['contracts']:,.0f} | Notional: <b>${row['notional_usd']:,.2f}</b>"
    )


def format_cross_arb_html(row: dict[str, Any]) -> str:
    return (
        f"<b>CROSS-VENUE {html.escape(str(row['signal_mode']))}: {html.escape(str(row['label']))}</b>\n"
        f"Direction: {html.escape(str(row['direction']))}\n"
        f"Poly YES: ${row['poly_yes_ask']:.4f} | Kalshi YES: ${row['kalshi_yes_ask']:.4f} (Div: {row['divergence_cents']:.1f}c)\n"
        f"Net Edge: <b>{row['net_edge_pct']:.2f}%</b> | Depth: ${row['max_usd_capacity']:,.2f}"
    )


def format_noise_desk_html(evt: dict[str, Any]) -> str:
    p = evt.get("panel") or {}
    return (
        f"<b>NOISE DESK [{html.escape(str(evt.get('kind') or 'EVENT'))}]</b>\n"
        f"{html.escape(str(evt.get('line') or ''))}\n"
        f"Panel: {html.escape(str(p.get('time_ny') or evt.get('time_ny') or ''))} ET | "
        f"Status: {html.escape(str(p.get('status') or ''))}\n"
        f"Band: {p.get('lower')}–{p.get('upper')} | VWAP: {p.get('vwap')} | Next: {html.escape(str(p.get('next_check') or '-'))}"
    )


def send_telegram_message(html_text: str) -> bool:
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return False

    url = f"https://api.telegram.org/bot{settings.telegram_bot_token}/sendMessage"
    payload = {
        "chat_id": settings.telegram_chat_id,
        "text": html_text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    with httpx.Client(timeout=15.0) as client:
        resp = client.post(url, json=payload)
    if resp.is_success:
        return True
    # Report Telegram's own reason, never the request URL: it contains the bot token
    try:
        reason = resp.json().get("description") or resp.reason_phrase
    except ValueError:
        reason = resp.reason_phrase
    raise TelegramSendError(f"Telegram HTTP {resp.status_code}: {reason}")


class TelegramSendError(RuntimeError):
    """Telegram rejected a message. The text carries Telegram's reason and never the bot token."""


def send_telegram_alert(ts: TickerScore) -> bool:
    return send_telegram_message(format_alert_html(ts))
