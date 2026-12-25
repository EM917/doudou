"""The approval gate. One call waits at a time, and anything but a valid Approve is a denial."""
import hashlib
import secrets
import threading
import time


class Approval:
    """One question to the owner, tied to the exact bytes of the call."""

    def __init__(self, payload, seconds):
        self.digest = hashlib.sha256(payload).hexdigest()
        self.nonce = secrets.token_hex(8)
        self.seconds, self.expires = seconds, time.time() + seconds  # wall clock: it counts while a laptop sleeps
        self.ready = float("inf")  # until then no tap counts, see on_phone in agent.py
        self.decision = None
        self.settled = threading.Event()
        self.card = None  # the number of the message with the card, if the owner can answer it in words
        self.words = ""  # that answer

    def button(self, verb):
        return f"{verb}:{self.nonce}:{self.digest[:32]}"  # Telegram allows 64 bytes

    def redeem(self, payload):
        """True once, and for the approved bytes alone. A call that asks may not run without it."""
        fits = self.decision == "approved" and hashlib.sha256(payload).hexdigest() == self.digest
        self.decision = "used"
        return fits


class Gate:
    def __init__(self, seconds):
        self.seconds = seconds
        self.pending = None
        self.lock = threading.RLock()

    def open(self, payload, seconds=None):
        with self.lock:
            self.settle("denied: another card replaced it")
            self.pending = Approval(payload, seconds or self.seconds)
            return self.pending

    def settle(self, decision):
        """Decide the pending call, if there still is one. The earliest decision wins."""
        with self.lock:
            approval, self.pending = self.pending, None
            if approval:
                approval.decision = decision
                approval.settled.set()

    def tap(self, button):
        """Handle a tap on a card. Return the decision, or None for a used, expired or unknown card."""
        with self.lock:
            approval = self.pending
            if approval is None or button not in (approval.button("a"), approval.button("d")):
                return None
            if time.time() > approval.expires:
                self.settle("denied: no answer in time")
                return None
            if time.time() < approval.ready:
                return "Too fast. Read the card, then tap again."
            self.settle("approved" if button == approval.button("a") else "denied by the owner")
            return approval.decision

    def answer(self, words, message):
        """The owner wrote instead of tapping. That denies the call and can never approve it. Return True if the words
        were taken, False if they are older than the card, and None if no card waits that takes any."""
        with self.lock:
            approval = self.pending
            if approval is None or approval.card is None:
                return None
            if message < approval.card:  # Telegram counts the messages of both sides together, in their order
                return False
            approval.words = words
            self.settle("denied by the owner with a message")
            return True

    def wait(self, approval):
        if not approval.settled.wait(approval.seconds):
            self.settle("denied: no answer in time")
        return approval.decision
