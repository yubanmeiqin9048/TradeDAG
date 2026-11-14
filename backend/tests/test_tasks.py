from pathlib import Path

from trading.config import Settings
from trading.deployment import initialize_database, open_runtime
from trading.services import OperationRequest


def test_manual_and_scheduled_requests_share_persisted_idempotent_progress(
    tmp_path: Path,
) -> None:
    settings = Settings(data_dir=tmp_path / "data")
    initialize_database(settings)
    request = OperationRequest(request_id="stable-001", action="buy_check")
    with open_runtime(settings) as runtime:
        accepted = runtime.tasks.submit(request, trigger="manual")
        repeated = runtime.tasks.submit(request, trigger="scheduler")
        assert accepted.operation_id == repeated.operation_id
        assert accepted.configuration_version == 1
        runtime.tasks.wait()
        progress = runtime.tasks.get(accepted.operation_id)
        assert progress is not None
        assert progress.status == "blocked"
        assert progress.error_code == "pool_not_configured"
        assert "股池配置" in progress.message
        operation_id = progress.operation_id
    with open_runtime(settings) as restarted:
        progress = restarted.tasks.get(operation_id)
        assert progress is not None
        assert progress.status == "blocked"
        assert (
            restarted.tasks.submit(request, trigger="manual").operation_id
            == operation_id
        )
