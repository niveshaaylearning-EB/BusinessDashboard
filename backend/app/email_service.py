import html as _html
import logging
import httpx
from app.config import settings

logger = logging.getLogger(__name__)

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
APP_NAME = "Equity Business Dashboard"


def mask_email(email: str) -> str:
    local, domain = email.split("@", 1)
    masked = local[0] + "*" * max(1, len(local) - 1)
    return f"{masked}@{domain}"


def _render(to_name: str, otp: str, purpose: str) -> tuple[str, str, str]:
    """(subject, plain text, html) for a sign-in or registration code."""
    if purpose == "register":
        subject = f"{otp} is your {APP_NAME} verification code"
        body    = "Enter this code to verify your Niveshaay email and finish creating your account:"
        expiry  = "10 minutes"
        note    = "Do not share this code with anyone. If you did not request it, ignore this email."
    else:
        subject = f"{otp} is your {APP_NAME} sign-in code"
        body    = "Use this code to finish signing in:"
        expiry  = "5 minutes"
        note    = "Do not share this code with anyone. If you did not try to sign in, tell your administrator."

    text = f"Hi {to_name},\n\n{body}\n\n{otp}\n\nValid for {expiry}, one-time use only.\n{note}"
    name = _html.escape(to_name)
    html = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:0;background:#ffffff;font-family:Arial,Helvetica,sans-serif;color:#111111;">
  <div style="max-width:480px;margin:40px auto;padding:0 16px;">
    <p style="font-size:14px;margin-bottom:4px;"><strong>{APP_NAME}</strong> &nbsp;·&nbsp; Niveshaay Investment Advisors</p>
    <hr style="border:none;border-top:1px solid #e5e7eb;margin:12px 0 24px;">
    <p style="font-size:15px;margin:0 0 8px;">Hi {name},</p>
    <p style="font-size:14px;color:#374151;margin:0 0 28px;">{body}</p>
    <div style="text-align:center;margin-bottom:28px;">
      <div style="font-size:42px;font-weight:700;letter-spacing:10px;color:#111111;font-family:monospace;">{otp}</div>
      <div style="font-size:12px;color:#6b7280;margin-top:10px;">Valid for <strong>{expiry}</strong> &nbsp;·&nbsp; one-time use only</div>
    </div>
    <p style="font-size:12px;color:#9ca3af;margin:0;">{note}</p>
    <hr style="border:none;border-top:1px solid #e5e7eb;margin:24px 0 12px;">
    <p style="font-size:11px;color:#d1d5db;margin:0;">Do not reply to this email.</p>
  </div>
</body>
</html>"""
    return subject, text, html


async def _send_zoho(client: httpx.AsyncClient, to_email: str, to_name: str, subject: str, text: str, html: str) -> None:
    """Zoho CPaaS / ZeptoMail send-mail API (same Zoho account as the distributor
    app). Tries each URL in turn; the next is used only if one can't be reached."""
    key = settings.zoho_mail_api_key
    if not key.lower().startswith("zoho-enczapikey"):
        key = f"Zoho-enczapikey {key}"
    payload = {
        "from": {"address": settings.from_email, "name": settings.from_name},
        "to": [{"email_address": {"address": to_email, "name": to_name}}],
        "subject": subject,
        "textbody": text,
        "htmlbody": html,
        "track_opens": False,
        "track_clicks": False,
    }
    last_err = None
    for url in [u.strip() for u in settings.zoho_mail_api_urls.split(",") if u.strip()]:
        try:
            resp = await client.post(url, json=payload, timeout=20.0, headers={
                "Authorization": key, "Content-Type": "application/json", "Accept": "application/json"})
        except httpx.TransportError as e:   # host unreachable: try the next one
            last_err = e
            continue
        if resp.status_code >= 300:
            raise RuntimeError(f"Zoho email returned {resp.status_code}: {resp.text[:300]}")
        return
    raise RuntimeError(f"Zoho email unreachable: {last_err}")


async def _send_brevo(client: httpx.AsyncClient, to_email: str, to_name: str, subject: str, html: str) -> None:
    resp = await client.post(
        BREVO_URL,
        headers={"api-key": settings.brevo_api_key, "Content-Type": "application/json"},
        json={
            "sender":      {"name": settings.from_name, "email": settings.from_email},
            "to":          [{"email": to_email, "name": to_name}],
            "subject":     subject,
            "htmlContent": html,
        },
        timeout=10.0,
    )
    if resp.status_code not in (200, 201, 202):
        raise RuntimeError(f"Brevo returned {resp.status_code}: {resp.text[:300]}")


async def send_otp_email(to_email: str, to_name: str, otp: str, purpose: str) -> None:
    """Send a code to `to_email`. purpose: 'register' | 'login'.
    Zoho first; Brevo only as a backup if Zoho fails and a Brevo key is set."""
    subject, text, html = _render(to_name, otp, purpose)
    async with httpx.AsyncClient() as client:
        if settings.zoho_mail_api_key:
            try:
                await _send_zoho(client, to_email, to_name, subject, text, html)
                return
            except Exception as e:
                if not settings.brevo_api_key:
                    logger.error("OTP email to %s failed (Zoho): %s", to_email, e)
                    raise
                logger.warning("OTP email to %s failed on Zoho, trying Brevo: %s", to_email, e)
        try:
            await _send_brevo(client, to_email, to_name, subject, html)
        except Exception as e:
            logger.error("OTP email delivery failed to %s: %s", to_email, e)
            raise
