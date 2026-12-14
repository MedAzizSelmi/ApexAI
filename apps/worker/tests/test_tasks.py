from apex_worker.tasks import ping


def test_ping_executes_locally():
    result = ping.apply().get()
    assert result["status"] == "pong"
