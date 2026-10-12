import pytest


@pytest.fixture(autouse=True)
def no_space_weather_network(monkeypatch):
    """Testene skal aldri hente røntgen-, proton- eller Kp-data fra nettet."""
    from radiovaer import static_build

    monkeypatch.setattr(static_build, "fetch_events", lambda: {"errors": []})
