import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import create_app  # noqa: E402
from app.config import TestConfig  # noqa: E402
from app.extensions import db  # noqa: E402
from seeds.seed_data import DEMO_PASSWORD, run  # noqa: E402


@pytest.fixture(autouse=True)
def no_network_mcp(monkeypatch):
    """테스트에서는 법제처 MCP 실서버를 부르지 않는다. 필요한 테스트가 가짜 응답으로 바꿔 끼운다."""
    from app.services import lawmcp

    def _blocked(*a, **k):
        raise lawmcp.McpError("테스트 환경: 네트워크 차단")
    monkeypatch.setattr(lawmcp, "_post", _blocked)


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
