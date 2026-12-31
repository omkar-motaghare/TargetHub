import os
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import Session

from app.db.models.invitation import UserInvitation
from app.db.models.user import User
from app.models.agent import Agent, AgentResource
from app.models.agent_config import AgentConfigApply, AgentConfigVersion
from app.models.agent_operation import AgentOperation
from app.models.audit import AuditLog
from app.models.reservation import Reservation
from app.models.session import TargetSession
from app.models.target import Target
from app.models.target_capability import TargetCapability

os.environ.setdefault("SECRET_KEY", "test-secret-key")


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
ALEMBIC_INI = BACKEND_DIR / "alembic.ini"
EXPECTED_HEAD = "20261231_02"


def _alembic_head() -> str:
    cfg = Config(str(ALEMBIC_INI))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    script = ScriptDirectory.from_config(cfg)
    heads = script.get_heads()
    assert len(heads) == 1
    return heads[0]


def _run_alembic(db_url: str, *args: str) -> str:
    env = os.environ.copy()
    env["SECRET_KEY"] = "test-secret-key"
    env["DATABASE_URL"] = db_url

    result = subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        text=True,
        capture_output=True,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"alembic {' '.join(args)} failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result.stdout + result.stderr


def test_alembic_graph_has_single_head():
    assert _alembic_head() == EXPECTED_HEAD


def test_migrations_apply_to_empty_database_and_reach_head(tmp_path: Path):
    db_path = tmp_path / "empty.sqlite3"
    db_url = f"sqlite:///{db_path}"

    _run_alembic(db_url, "upgrade", "head")

    engine = create_engine(db_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())

    expected = {
        "targets",
        "target_capabilities",
        "reservations",
        "target_sessions",
        "agents",
        "agent_resources",
        "agent_enrollments",
        "agent_operations",
        "agent_config_versions",
        "agent_config_applies",
        "users",
        "user_invitations",
        "audit_logs",
        "alembic_version",
    }
    assert expected.issubset(tables)

    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == _alembic_head()


def test_representative_records_can_be_created_after_migrations(tmp_path: Path):
    db_path = tmp_path / "records.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "head")

    engine = create_engine(db_url)
    now = datetime.now(UTC)

    with Session(engine) as db:
        user = User(username="dev-user", password_hash="hash", roles="admin", created_at=now)
        target = Target(name="BOARD-01", status="available", enabled=True)
        agent = Agent(name="lab-agent-01", hostname="lab-host", status="online", enabled=True)
        db.add_all([user, target, agent])
        db.flush()
        agent.agent_build_id = "sha.testbuild"
        agent.agent_sha256 = "a" * 64

        resource = AgentResource(
            agent_id=agent.id,
            resource_key="/dev/ttyUSB0",
            resource_type="serial",
            display_name="ttyUSB0",
            resource_metadata={"path": "/dev/ttyUSB0"},
            available=True,
        )
        db.add(resource)
        db.flush()

        capability = TargetCapability(
            target_id=target.id,
            agent_id=agent.id,
            resource_id=resource.id,
            name="Serial Console",
            capability_type="serial",
            provider_key="serial-demo",
            provider_config={"baudrate": 115200},
            enabled=True,
        )
        reservation = Reservation(
            id=str(uuid.uuid4()),
            target_id=target.id,
            user_id=user.username,
            starts_at=now,
            ends_at=now + timedelta(minutes=30),
            status="active",
        )
        session = TargetSession(
            id=str(uuid.uuid4()),
            reservation_id=reservation.id,
            target_id=target.id,
            user_id=user.username,
            capability_type="serial",
            provider_key="serial-demo",
            capability_id=capability.id,
            agent_id=agent.id,
            resource_id=resource.id,
            status="active",
            expires_at=now + timedelta(minutes=30),
        )
        operation = AgentOperation(
            agent_id=agent.id,
            session_id=session.id,
            resource_id=resource.id,
            resource_key=resource.resource_key,
            resource_type=resource.resource_type,
            resource_metadata=resource.resource_metadata,
            operation="read",
            params={"size": 32},
            status="completed",
            requested_by=user.username,
            detail="ok",
            result_data={"bytes_read": 0, "data_text": "", "data_hex": ""},
            completed_at=now,
        )
        audit = AuditLog(
            user_id=user.username,
            action="provider.execute",
            target_id=target.id,
            session_id=session.id,
            provider_key="serial-demo",
            capability_type="serial",
            operation="read",
            success=True,
            detail="ok",
        )
        invitation = UserInvitation(
            token_hash="a" * 64,
            role="user",
            email="invitee@example.com",
            display_name="Invited User",
            created_by=user.username,
            expires_at=now + timedelta(days=3),
        )

        db.add_all([capability, reservation, session, operation, audit, invitation])
        db.flush()
        config_version = AgentConfigVersion(
            agent_id=agent.id,
            version=1,
            schema_version=1,
            desired_config={"schema_version": 1, "resources": []},
            config_sha256="a" * 64,
            created_by=user.username,
        )
        db.add(config_version)
        db.flush()
        db.add(
            AgentConfigApply(
                agent_id=agent.id,
                config_version_id=config_version.id,
                reported_version=1,
                status="pending",
            )
        )
        db.commit()

    with Session(engine) as db:
        assert db.query(User).count() == 1
        assert db.query(Target).count() == 1
        assert db.query(TargetCapability).count() == 1
        assert db.query(Agent).count() == 1
        assert db.query(AgentResource).count() == 1
        assert db.query(Reservation).count() == 1
        assert db.query(TargetSession).count() == 1
        assert db.query(AgentOperation).count() == 1
        assert db.query(AuditLog).count() == 1
        assert db.query(UserInvitation).count() == 1
        assert db.query(AgentConfigVersion).count() == 1
        assert db.query(AgentConfigApply).count() == 1


def test_upgrade_from_existing_branch_revision_to_head(tmp_path: Path):
    db_path = tmp_path / "upgrade.sqlite3"
    db_url = f"sqlite:///{db_path}"

    _run_alembic(db_url, "upgrade", "c1d2e3f4a5b6")

    engine = create_engine(db_url)
    tables = set(inspect(engine).get_table_names())
    assert "agent_enrollments" in tables
    assert "users" not in tables
    assert "audit_logs" not in tables

    _run_alembic(db_url, "upgrade", "head")

    tables = set(inspect(engine).get_table_names())
    assert "users" in tables
    assert "audit_logs" in tables
    assert "agent_config_versions" in tables
    assert "agent_config_applies" in tables

    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == _alembic_head()


def test_deploy_removal_migration_scrubs_existing_records(tmp_path: Path):
    db_path = tmp_path / "deploy-removal.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "20261229_01")

    engine = create_engine(db_url)
    with Session(engine) as db:
        target = Target(name="DEPLOY-BOARD", status="available", enabled=True)
        agent = Agent(
            name="deploy-agent",
            hostname="lab-host",
            status="online",
            enabled=True,
            profile_catalog=[
                {"profile_id": "flash", "resource_type": "deploy"},
                {"profile_id": "gdb", "resource_type": "tunnel"},
            ],
        )
        db.add_all([target, agent])
        db.flush()
        resource = AgentResource(
            agent_id=agent.id,
            resource_key="deploy:flash",
            resource_type="deploy",
            display_name="Flash",
            resource_metadata={},
            available=True,
        )
        db.add(resource)
        db.flush()
        db.add(
            TargetCapability(
                target_id=target.id,
                agent_id=agent.id,
                resource_id=resource.id,
                name="Flash",
                capability_type="deploy",
                provider_config={},
                enabled=True,
            )
        )
        db.add(
            AgentConfigVersion(
                agent_id=agent.id,
                version=1,
                schema_version=1,
                desired_config={
                    "schema_version": 1,
                    "resources": [
                        {
                            "resource_key": "deploy:flash",
                            "resource_type": "deploy",
                            "display_name": "Flash",
                            "metadata": {"profile_id": "flash"},
                        },
                        {
                            "resource_key": "tunnel:gdb",
                            "resource_type": "tunnel",
                            "display_name": "GDB",
                            "metadata": {
                                "host": "127.0.0.1",
                                "port": 3333,
                                "protocol": "gdb",
                            },
                        },
                    ],
                },
                config_sha256="old-digest",
                created_by="admin",
            )
        )
        db.commit()

    _run_alembic(db_url, "upgrade", "head")

    with Session(engine) as db:
        assert db.query(TargetCapability).count() == 0
        assert db.query(AgentResource).count() == 0
        saved_agent = db.query(Agent).one()
        assert saved_agent.profile_catalog == [
            {"profile_id": "gdb", "resource_type": "tunnel"}
        ]
        version = db.query(AgentConfigVersion).one()
        assert [item["resource_type"] for item in version.desired_config["resources"]] == [
            "tunnel"
        ]
        assert version.config_sha256 != "old-digest"

    assert "artifacts" not in inspect(engine).get_table_names()


def test_simulated_provider_migration_removes_legacy_rows_and_closes_sessions(tmp_path: Path):
    db_path = tmp_path / "simulated-removal.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "20261231_01")

    engine = create_engine(db_url)
    now = datetime.now(UTC)
    with Session(engine) as db:
        target = Target(name="LEGACY-BOARD", status="available", enabled=True)
        agent = Agent(name="legacy-agent", hostname="lab-host", status="online", enabled=True)
        db.add_all([target, agent])
        db.flush()

        legacy_resource = AgentResource(
            agent_id=agent.id,
            resource_key="sim://uart0",
            resource_type="serial",
            display_name="Legacy serial",
            resource_metadata={"simulated": True},
            available=True,
        )
        real_resource = AgentResource(
            agent_id=agent.id,
            resource_key="/dev/ttyUSB0",
            resource_type="serial",
            display_name="USB serial",
            resource_metadata={"path": "/dev/ttyUSB0"},
            available=True,
        )
        db.add_all([legacy_resource, real_resource])
        db.flush()

        legacy_capability = TargetCapability(
            target_id=target.id,
            name="Legacy console",
            capability_type="serial",
            provider_config={"mode": "simulated"},
            agent_id=agent.id,
            resource_id=legacy_resource.id,
            enabled=True,
        )
        real_capability = TargetCapability(
            target_id=target.id,
            name="Real console",
            capability_type="serial",
            provider_config={},
            agent_id=agent.id,
            resource_id=real_resource.id,
            enabled=True,
        )
        db.add_all([legacy_capability, real_capability])
        db.flush()

        reservation = Reservation(
            id=str(uuid.uuid4()),
            target_id=target.id,
            user_id="admin",
            starts_at=now,
            ends_at=now + timedelta(minutes=30),
            status="active",
        )
        db.add(reservation)
        db.flush()
        session = TargetSession(
            id=str(uuid.uuid4()),
            reservation_id=reservation.id,
            target_id=target.id,
            user_id="admin",
            capability_type="serial",
            provider_key="legacy",
            capability_id=legacy_capability.id,
            agent_id=agent.id,
            resource_id=legacy_resource.id,
            status="active",
            expires_at=now + timedelta(minutes=30),
        )
        db.add(session)
        db.commit()
        session_id = session.id

    _run_alembic(db_url, "upgrade", "head")

    with Session(engine) as db:
        assert [
            capability.name for capability in db.query(TargetCapability).all()
        ] == ["Real console"]
        assert [resource.resource_key for resource in db.query(AgentResource).all()] == [
            "/dev/ttyUSB0"
        ]
        migrated_session = db.get(TargetSession, session_id)
        assert migrated_session is not None
        assert migrated_session.status == "closed"
        assert migrated_session.ended_at is not None
        assert migrated_session.capability_id is None
        assert migrated_session.resource_id is None


def test_agent_config_migration_downgrade_and_reupgrade(tmp_path: Path):
    db_path = tmp_path / "config-downgrade.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "head")
    _run_alembic(db_url, "downgrade", "20261214_01")

    inspector = inspect(create_engine(db_url))
    assert "agent_config_versions" not in inspector.get_table_names()
    assert "agent_config_applies" not in inspector.get_table_names()
    assert "profile_catalog" not in {
        column["name"] for column in inspector.get_columns("agents")
    }

    _run_alembic(db_url, "upgrade", "head")
    engine = create_engine(db_url)
    assert "agent_config_versions" in inspect(engine).get_table_names()


def test_file_transfer_migration_is_additive_and_reversible(tmp_path: Path):
    db_path = tmp_path / "file-transfer-migration.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "20261228_01")
    before = inspect(create_engine(db_url))
    assert "file_transfers" not in before.get_table_names()
    assert "agent_operations" in before.get_table_names()

    _run_alembic(db_url, "upgrade", "head")
    after = inspect(create_engine(db_url))
    assert {"file_transfers", "file_transfer_quota_usage"}.issubset(
        set(after.get_table_names())
    )
    with create_engine(db_url).connect() as connection:
        global_quota = connection.execute(
            text(
                "SELECT reserved_bytes, active_count FROM file_transfer_quota_usage "
                "WHERE scope_kind='global' AND scope_id=''"
            )
        ).one()
        assert tuple(global_quota) == (0, 0)

    _run_alembic(db_url, "downgrade", "20261228_01")
    reverted = inspect(create_engine(db_url))
    assert "file_transfers" not in reverted.get_table_names()
    assert "agent_operations" in reverted.get_table_names()


def test_agent_build_identity_migration_is_additive_and_reversible(tmp_path: Path):
    db_path = tmp_path / "agent-build-identity.sqlite3"
    db_url = f"sqlite:///{db_path}"
    _run_alembic(db_url, "upgrade", "20261228_02")
    before = inspect(create_engine(db_url))
    before_columns = {column["name"] for column in before.get_columns("agents")}
    assert "agent_build_id" not in before_columns
    assert "agent_sha256" not in before_columns

    _run_alembic(db_url, "upgrade", "head")
    after = inspect(create_engine(db_url))
    after_columns = {column["name"] for column in after.get_columns("agents")}
    assert "agent_build_id" in after_columns
    assert "agent_sha256" in after_columns

    _run_alembic(db_url, "downgrade", "20261228_02")
    reverted = inspect(create_engine(db_url))
    reverted_columns = {column["name"] for column in reverted.get_columns("agents")}
    assert "agent_build_id" not in reverted_columns
    assert "agent_sha256" not in reverted_columns
