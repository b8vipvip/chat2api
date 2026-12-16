from app.web_chat_worker_admission_v1 import select_web_chat_worker


class FakeRegistry:
    def __init__(self, online, ready=None, cooldown=None):
        self._online = list(online)
        self._ready = ready or {}
        self._cooldown = cooldown or {}

    def online_client_ids(self):
        return list(self._online)

    def chatgpt_routing_ready(self, client_id):
        return self._ready.get(client_id, True)

    def rate_limit_remaining_seconds(self, client_id):
        return self._cooldown.get(client_id, 0)


class FakeBroker:
    def __init__(self, used, limits):
        self.used = used
        self.limits = limits

    def client_used_units(self, client_id):
        return self.used.get(client_id, 0)

    def can_accept(self, client_id, units=1):
        return self.used.get(client_id, 0) + units <= self.limits.get(client_id, 1)


def test_worker_with_active_request_is_still_selected_when_account_has_spare_capacity():
    registry = FakeRegistry(["worker-a"])
    broker = FakeBroker({"worker-a": 1}, {"worker-a": 5})
    worker, must_queue = select_web_chat_worker(registry, broker)
    assert worker == "worker-a"
    assert must_queue is False


def test_worker_at_account_limit_is_selected_for_fifo_queue_not_reported_offline():
    registry = FakeRegistry(["worker-a"])
    broker = FakeBroker({"worker-a": 1}, {"worker-a": 1})
    worker, must_queue = select_web_chat_worker(registry, broker)
    assert worker == "worker-a"
    assert must_queue is True


def test_least_loaded_ready_worker_is_selected_when_all_workers_are_at_capacity():
    registry = FakeRegistry(["worker-a", "worker-b"])
    broker = FakeBroker({"worker-a": 4, "worker-b": 2}, {"worker-a": 4, "worker-b": 2})
    worker, must_queue = select_web_chat_worker(registry, broker)
    assert worker == "worker-b"
    assert must_queue is True


def test_spare_capacity_worker_is_preferred_over_more_loaded_worker():
    registry = FakeRegistry(["worker-a", "worker-b"])
    broker = FakeBroker({"worker-a": 1, "worker-b": 2}, {"worker-a": 1, "worker-b": 5})
    worker, must_queue = select_web_chat_worker(registry, broker)
    assert worker == "worker-b"
    assert must_queue is False


def test_rate_limited_and_not_ready_workers_are_excluded():
    registry = FakeRegistry(
        ["worker-a", "worker-b", "worker-c"],
        ready={"worker-a": True, "worker-b": False, "worker-c": True},
        cooldown={"worker-a": 12, "worker-c": 0},
    )
    broker = FakeBroker({}, {"worker-a": 5, "worker-c": 5})
    worker, must_queue = select_web_chat_worker(registry, broker)
    assert worker == "worker-c"
    assert must_queue is False


def test_no_online_ready_worker_returns_none():
    registry = FakeRegistry(["worker-a"], ready={"worker-a": False})
    broker = FakeBroker({}, {"worker-a": 5})
    assert select_web_chat_worker(registry, broker) == (None, False)
