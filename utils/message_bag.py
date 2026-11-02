"""Random-but-even message rotation for multi-message campaigns."""
import random


class MessageBag:
    """
    Shuffled "bag": every message is used once before any repeats, and the first
    message of a refilled bag never equals the last one sent — so consecutive groups
    never get the same text (when there are 2+ messages).
    """
    def __init__(self, items: list, rng: random.Random | None = None):
        self._items = list(items)
        self._rng = rng or random.Random()
        self._bag: list = []
        self._last = None

    def _refill(self):
        self._bag = list(range(len(self._items)))
        self._rng.shuffle(self._bag)
        if len(self._bag) > 1 and self._bag[-1] == self._last:
            # next pop() takes from the end; avoid an immediate repeat
            self._bag[0], self._bag[-1] = self._bag[-1], self._bag[0]

    def next(self):
        if not self._items:
            return None
        if not self._bag:
            self._refill()
        idx = self._bag.pop()
        self._last = idx
        return self._items[idx]
