"""Provider seam for the scheduler extraction.

BACH keeps its legacy scheduler until parity is proven. New deployments can
install ``ellmos-scheduler`` and opt into the independent module through this
single import boundary instead of adding more scheduler logic to BACH.

Rollback rule (MODULRUECKTRANSFER-PLAN section 4, rule 1): setting the
environment variable ``BACH_USE_EXTERNAL_SCHEDULER=0`` forces BACH back onto
the internal legacy path immediately, even when the external module is
importable. No other switch is required to revert a deployment.
"""

from __future__ import annotations

import importlib
import importlib.util
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

EXTERNAL_MODULE = "ellmos_scheduler"
ROLLBACK_ENV_VAR = "BACH_USE_EXTERNAL_SCHEDULER"
ADAPTER_FACTORY = "create_bach_adapter"
_ROLLBACK_OFF_VALUES = {"0", "false", "no", "off"}


def external_scheduler_state_db(data_dir: Path) -> Path:
    """Resolve the configured native store used by scheduler consumers."""
    configured = os.environ.get("BACH_EXTERNAL_SCHEDULER_DB")
    if configured:
        return Path(configured).expanduser().resolve()
    return data_dir / "scheduler_external" / "state.db"


@dataclass(frozen=True)
class SchedulerProvider:
    name: str
    external: bool
    module: str | None
    reason: str


def _rollback_forced() -> bool:
    return os.environ.get(ROLLBACK_ENV_VAR, "").strip().lower() in _ROLLBACK_OFF_VALUES


def probe_scheduler_provider() -> SchedulerProvider:
    """Describe the available provider without importing or starting it."""
    if _rollback_forced():
        return SchedulerProvider(
            name="bach-legacy",
            external=False,
            module=None,
            reason=f"rollback switch {ROLLBACK_ENV_VAR}=0 forces the internal scheduler",
        )
    if importlib.util.find_spec(EXTERNAL_MODULE) is not None:
        return SchedulerProvider(
            name="ellmos-scheduler",
            external=True,
            module=EXTERNAL_MODULE,
            reason="independent module is importable",
        )
    return SchedulerProvider(
        name="bach-legacy",
        external=False,
        module=None,
        reason="ellmos-scheduler is not installed in this environment",
    )


def load_external_scheduler() -> Any:
    """Import the independent scheduler explicitly.

    No silent fallback is used here: callers that choose the external provider
    must receive a clear import error if deployment wiring is incomplete.
    """
    return importlib.import_module(EXTERNAL_MODULE)


def create_external_scheduler_adapter(state_db: Any, **options: Any) -> Any:
    """Build a ``BachSchedulerAdapter`` for the external scheduler store.

    This is the only sanctioned way for BACH handlers to obtain the external
    adapter. It fails closed with a clear contract error if the installed
    module does not export ``create_bach_adapter`` (wiring contract of
    ellmos-scheduler >= 0.3).
    """
    module = load_external_scheduler()
    factory = getattr(module, ADAPTER_FACTORY, None)
    if factory is None:
        raise AttributeError(
            f"{EXTERNAL_MODULE} does not export {ADAPTER_FACTORY}(); "
            "ellmos-scheduler >= 0.3 with the BACH adapter contract is required"
        )
    return factory(state_db, **options)


def create_documentation_scheduler(
    state_db: Any, executor: Any, *, worker_id: str
) -> Any:
    """Compose a BACH executor with the existing module's scheduling authority."""
    if not probe_scheduler_provider().external:
        raise RuntimeError("External scheduler unavailable or rollback requested")
    module = load_external_scheduler()
    # Check before adapter construction: older modules must not create/migrate
    # state and then silently retain the starvation-prone replay behavior.
    if (
        getattr(module, "MISFIRE_POLICY_SCHEMA", None) != "ellmos.scheduler.misfire-policy.v1"
        or not callable(getattr(getattr(module, "SchedulerStore", None), "set_misfire_policy", None))
    ):
        raise RuntimeError("scheduler_misfire_policy_unavailable")
    registry = module.ExecutorRegistry(include_standard=False)

    def execute(payload, timeout_seconds):
        try:
            value = executor(payload, timeout_seconds)
            import json

            return module.ExecutionResult(
                "succeeded", exit_code=0, output=json.dumps(value, ensure_ascii=False)
            )
        except Exception:  # noqa: BLE001 - native errors may contain private configuration
            # Native API responses/configuration can contain private details.
            return module.ExecutionResult(
                "failed", error="documentation_dispatch_failed"
            )

    registry.register("bach-docs", execute)
    return create_external_scheduler_adapter(
        state_db, registry=registry, worker_id=worker_id
    )
