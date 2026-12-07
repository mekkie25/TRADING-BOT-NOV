"""Run-finished / failed / crashed alerts (Part 2 item 6).

The old bot (old-bot/engine/matrix.py, WhatsAppNotifier) sent alerts through
CallMeBot's WhatsApp API using WHATSAPP_PHONE and WHATSAPP_API_KEY. That is the
method reused here. If SMTP settings are also present, the same message is
emailed as well; otherwise email is simply skipped and WhatsApp is used alone.

No secret is ever printed. Missing settings mean alerts are off, not an error.
"""

import os
import smtplib
import threading
import time
import urllib.parse
import urllib.request
from email.message import EmailMessage
from typing import Optional


def _whatsapp(message: str) -> bool:
    phone = os.getenv("WHATSAPP_PHONE", "").strip()
    api_key = os.getenv("WHATSAPP_API_KEY", "").strip()
    if not phone or not api_key:
        return False
    try:
        clean_phone = phone.replace("+", "").replace(" ", "")
        url = (
            "https://api.callmebot.com/whatsapp.php"
            f"?phone={clean_phone}&text={urllib.parse.quote(message)}&apikey={api_key}"
        )
        request = urllib.request.Request(url, headers={"User-Agent": "TradingBot/1.0"})
        with urllib.request.urlopen(request, timeout=8) as response:
            body = response.read().decode("utf-8", errors="ignore")
        return "Message Sent" in body or "ok" in body.lower()
    except Exception:
        return False


def _email(message: str) -> bool:
    host = os.getenv("SMTP_HOST", "").strip()
    user = os.getenv("SMTP_USER", "").strip()
    password = os.getenv("SMTP_PASSWORD", "").strip()
    to_address = os.getenv("ALERT_EMAIL_TO", "").strip() or user
    if not host or not user or not password or not to_address:
        return False
    try:
        mail = EmailMessage()
        mail["Subject"] = "Trading bot run alert"
        mail["From"] = user
        mail["To"] = to_address
        mail.set_content(message)
        port = int(os.getenv("SMTP_PORT", "587"))
        with smtplib.SMTP(host, port, timeout=10) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(mail)
        return True
    except Exception:
        return False


def alerts_configured() -> dict:
    return {
        "whatsapp": bool(
            os.getenv("WHATSAPP_PHONE", "").strip()
            and os.getenv("WHATSAPP_API_KEY", "").strip()
        ),
        "email": bool(
            os.getenv("SMTP_HOST", "").strip()
            and os.getenv("SMTP_USER", "").strip()
            and os.getenv("SMTP_PASSWORD", "").strip()
        ),
        "method": "WhatsApp (CallMeBot), copied from the old bot; email if SMTP settings exist",
    }


def send_alert(message: str) -> dict:
    settings = alerts_configured()
    sent_whatsapp = _whatsapp(message) if settings["whatsapp"] else False
    sent_email = _email(message) if settings["email"] else False
    return {
        "whatsapp": sent_whatsapp,
        "email": sent_email,
        "configured": settings,
        "message": message,
    }


def notify_run_result(job: dict, result_name: Optional[str] = None) -> dict:
    status = str(job.get("status") or "unknown")
    label = result_name or job.get("jobId") or "backtest"
    text = (
        f"Trading bot run {label}: {status}. "
        f"Step: {job.get('currentStep', 'no detail')}"
    )
    return send_alert(text)


_WATCHER_STARTED = False
_SEEN: dict = {}


def watch_runs(interval_seconds: float = 5.0) -> None:
    """Poll the API's JOBS and alert once per run when it finishes or fails.

    Imported lazily so research.routes can import this module while api.py is
    still loading. A crashed backend cannot alert; the next start reports any
    run that is still marked running as interrupted.
    """
    global _WATCHER_STARTED
    if _WATCHER_STARTED:
        return
    _WATCHER_STARTED = True

    def loop() -> None:
        notifier = ("whatsapp" if alerts_configured()["whatsapp"] else "") or (
            "email" if alerts_configured()["email"] else ""
        )
        if not notifier:
            return
        while True:
            try:
                import api as backend

                for job_id, job in list(getattr(backend, "JOBS", {}).items()):
                    status = job.get("status")
                    if status not in ("completed", "failed", "cancelled"):
                        continue
                    if _SEEN.get(job_id) == status:
                        continue
                    _SEEN[job_id] = status
                    notify_run_result(job, job.get("resultId") or job_id)
            except Exception:
                pass
            time.sleep(interval_seconds)

    threading.Thread(target=loop, name="run-alert-watcher", daemon=True).start()
