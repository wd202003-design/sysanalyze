class Cache:
    def __init__(self):
        self.slots = {}

    def get(self, key):
        if key not in self.slots:
            self.slots[key] = load(key)
        return self.slots[key]


def load(key):
    return object()
