from jobs import queue


class FakeQueue:
    def __init__(self):
        self.calls = []

    def enqueue(self, func, *args, **kwargs):
        self.calls.append((func, args, kwargs))

        class Job:
            id = "rq-1"

        return Job()


def test_enqueue_uses_long_timeout(monkeypatch):
    fake = FakeQueue()
    monkeypatch.setattr(queue.django_rq, "get_queue", lambda name: fake)

    assert queue.enqueue("jobs.tasks.run_pack", 5, job_id="rq-1") == "rq-1"
    assert fake.calls == [
        ("jobs.tasks.run_pack", (5,), {"job_timeout": 172800, "job_id": "rq-1"}),
    ]


def test_queue_name_is_transfers(monkeypatch):
    names = []
    monkeypatch.setattr(
        queue.django_rq, "get_queue", lambda name: names.append(name) or FakeQueue()
    )
    queue.enqueue("x", 1, job_id="rq-1")

    assert names == ["transfers"]
