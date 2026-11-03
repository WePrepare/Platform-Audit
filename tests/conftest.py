import pytest
from backend_AUDIT.main import create_app
from backend_AUDIT.store import Store
from fastapi.testclient import TestClient
from mnemos_audit.audit import Audit

TOKEN = "test-token"


def client_transport(client):
    """In-process 'network': posts the SDK's exact bytes to the FastAPI app. No sockets."""
    def t(url, headers, body):
        r = client.post("/v1/ingest", content=body, headers=headers)
        return r.status_code, r.json()
    return t


@pytest.fixture
def store(tmp_path):
    return Store(f"sqlite:///{tmp_path / 'audit.db'}")


@pytest.fixture
def client(store):
    return TestClient(create_app(store, service_token=TOKEN))


@pytest.fixture
def make_audit(tmp_path, client):
    def make(module="M13", transport=None, **kw):
        a = Audit()
        a.configure(module, code_version="t1", spool_dir=tmp_path / f"spool-{module}", token=TOKEN,
                    transport=transport or client_transport(client), autodrain=False, fsync=False,
                    pseudo_key="k", **kw)
        return a
    return make
