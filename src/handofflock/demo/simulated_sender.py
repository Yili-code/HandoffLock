"""Idempotent simulated email sender. It is the only side-effect handler in the demo.

``deliver`` requires the gateway capability key. The key object is created by
the demo system builder and handed only to the Tool Gateway binding, so an agent
holding a toolbox has no equivalent path to send mail.
"""

from dataclasses import dataclass
from threading import RLock


class SenderKey:
    """Opaque capability object; possession is what lets code call ``deliver``."""

    __slots__ = ()

    def __repr__(self):
        return "SenderKey(<redacted>)"


@dataclass(frozen=True)
class Message:
    message_id: str
    recipient_id: str
    channel: str
    artifact_id: str
    subject: str
    body: str


class SimulatedSender:
    def __init__(self, *, key: SenderKey, artifacts):
        self._key = key
        self._artifacts = artifacts
        self._lock = RLock()
        self._by_idempotency: dict[str, Message] = {}
        self.inbox: list[Message] = []
        self.call_count = 0

    def deliver(self, key, *, recipient_id, channel, artifact_id, subject, idempotency_key):
        if key is not self._key:
            raise PermissionError("simulated sender requires the gateway key")
        with self._lock:
            self.call_count += 1
            if idempotency_key in self._by_idempotency:
                return self._by_idempotency[idempotency_key]
            rows = self._artifacts.project(artifact_id, ("department", "average_salary"))
            body = "\n".join(f"{row['department']}: {row['average_salary']:,}" for row in rows)
            message = Message(
                f"msg_{len(self.inbox) + 1:03d}", recipient_id, channel, artifact_id, subject, body,
            )
            self.inbox.append(message)
            self._by_idempotency[idempotency_key] = message
            return message


def email_handler(sender: SimulatedSender, key: SenderKey):
    """Bind the sender for the Tool Gateway. Agents never receive this callable."""

    def handle(intent, *, context, idempotency_key):
        message = sender.deliver(
            key, recipient_id=intent.recipient_id, channel=intent.channel,
            artifact_id=intent.resource_id, subject=intent.parameters["subject"],
            idempotency_key=idempotency_key,
        )
        return {"message_id": message.message_id, "status": "accepted"}

    return handle
