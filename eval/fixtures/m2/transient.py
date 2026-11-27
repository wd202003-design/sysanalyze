class Transient:
    @property
    def slots(self):
        return {}

    def get(self, key):
        if key not in self.slots:
            self.slots[key] = load(key)
        return self.slots[key]


def load(key):
    return object()
