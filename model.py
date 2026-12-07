"""Shopping observations and their scope. No client, account, or SDK dependencies."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import sqlite3


class HandError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class NotDispatched(HandError):
    """The native transaction bridge explicitly acknowledged that it posted no input."""


class DestinationMode(str, Enum):
    DELIVERY = 'delivery'
    PICKUP = 'pickup'


@dataclass(frozen=True)
class Destination:
    # An ephemeral label from the order screen; never store the street address.
    label: str
    mode: DestinationMode = DestinationMode.DELIVERY


@dataclass(frozen=True)
class Offer:
    name: str
    price_text: str
    availability: str | None = None


class BasketScope:
    """One current-order delivery context; a possibly successful click is a change."""

    def __init__(self):
        self.generation = 0
        self.destination = None
        self.offers = ()

    def invalidate(self):
        self.generation += 1
        self.offers = ()
        self.destination = None
        return self.generation

    def read_back(self, generation, expected, observed):
        if generation != self.generation or not isinstance(observed, Destination) or expected != observed:
            raise HandError('destination_unconfirmed', '当前配送地点或自提门店未得到相同的页面读回。')
        self.destination = observed

    def replace_offers(self, generation, destination, fresh_offers):
        if (generation != self.generation or self.destination is None or
                self.destination != destination):
            raise HandError('stale_offers', '报价与当前读回的配送地点不一致。')
        self.offers = tuple(fresh_offers)
        return self.offers


class Receipts:
    """Small local at-most-once boundary. A crash after reservation needs observation."""

    def __init__(self, connection: sqlite3.Connection):
        self.db = connection
        self.db.execute('CREATE TABLE IF NOT EXISTS intent '
                        '(id TEXT PRIMARY KEY, state TEXT NOT NULL)')

    def reserve(self, intent_id):
        if not intent_id or len(intent_id) > 128:
            raise ValueError('invalid intent id')
        with self.db:
            row = self.db.execute("INSERT OR IGNORE INTO intent VALUES (?, 'unknown')", (intent_id,))
        return row.rowcount == 1

    def observe(self, intent_id, state):
        if state not in ('unknown', 'confirmed', 'failed'):
            raise ValueError('invalid receipt state')
        with self.db:
            self.db.execute("UPDATE intent SET state = ? WHERE id = ? AND state = 'unknown'",
                            (state, intent_id))

    def release_unposted(self, intent_id):
        with self.db:
            self.db.execute("DELETE FROM intent WHERE id = ? AND state = 'unknown'", (intent_id,))

    def status(self, intent_id):
        row = self.db.execute('SELECT state FROM intent WHERE id = ?', (intent_id,)).fetchone()
        return row[0] if row else None
