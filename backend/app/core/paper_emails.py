"""The one email the platform sends about a paper: to its submitter, once it is reviewed."""
import html
import uuid
from dataclasses import dataclass

from app.core.config import settings


@dataclass(frozen=True)
class PaperReviewedEmail:
    to: str
    paper_id: uuid.UUID
    title: str
    accepted: int

    def message(self) -> dict[str, str]:
        """``send_email`` keyword arguments. The title comes from the submitter
        and is escaped in the html part, since the mail goes out under the
        platform's domain."""
        link = f"{settings.FRONTEND_URL}/p/{self.paper_id}"
        title = html.escape(self.title)
        safe_link = html.escape(link, quote=True)
        return {
            "to": self.to,
            "subject": f'Your paper "{self.title}" has been reviewed',
            "html": (
                f"<p><strong>{title}</strong> has been reviewed: "
                f"{self.accepted} arguments were accepted.</p>"
                f"<p>Pick the best and worst arguments; the best one's author "
                f"gains a point of budget and the worst one's loses one.</p>"
                f'<p><a href="{safe_link}">Read the arguments</a></p>'
            ),
            "text": (
                f"{self.title} has been reviewed: {self.accepted} arguments were "
                "accepted.\n\nPick the best and worst arguments; the best one's "
                "author gains a point of budget and the worst one's loses one.\n\n"
                f"{link}"
            ),
        }
