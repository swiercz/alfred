import asyncio, email, imaplib, smtplib
from email.message import EmailMessage
from email.utils import parseaddr
from app.config import settings

class GmailGateway:
    def __init__(self, orchestrator):
        self.orchestrator = orchestrator

    def _send_reply(self, to_addr: str, subject: str, body: str):
        msg = EmailMessage()
        msg["From"], msg["To"] = settings.gmail_user, to_addr
        msg["Subject"] = subject if subject.startswith("Re:") else f"Re: {subject}"
        msg.set_content(body)
        with smtplib.SMTP_SSL(settings.gmail_smtp_host, 465) as s:
            s.login(settings.gmail_user, settings.gmail_app_password)
            s.send_message(msg)

    async def poll_loop(self):
        if not settings.gmail_user or not settings.gmail_app_password: return
        while True:
            await asyncio.sleep(settings.gmail_poll_interval_sec)
