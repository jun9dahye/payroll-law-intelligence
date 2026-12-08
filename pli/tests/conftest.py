import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.config import TestConfig  # noqa: E402
from app.extensions import db  # noqa: E402
from seeds.seed_data import DEMO_PASSWORD, run  # noqa: E402


@pytest.fixture()
def app():
    app = create_app(TestConfig)
    with app.app_context():
        run()
        from seeds.demo_v2 import run_v2
        run_v2(verbose=False)
        yield app
        db.session.remove()


@pytest.fixture()
def client(app):
    return app.test_client()


def login(client, emp):
    return client.post("/login", data={"employee_no": emp, "password": DEMO_PASSWORD}, follow_redirects=False)


@pytest.fixture()
def as_user(client):
    def _as(emp):
        client.post("/logout")
        r = login(client, emp)
        assert r.status_code == 302, r.data[:200]
        return client
    return _as
