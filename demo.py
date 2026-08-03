"""Public demo mode. Off unless INTAKE_DEMO is set.

The demo is the doorway; the repository is the argument. The banner says so
and links back, because a dashboard full of synthetic SKUs proves nothing on
its own. What is worth looking at is the frozen eval sets, the append-only
store and the gate, none of which are visible from a screenshot.

Every session gets its own sandbox. Streamlit Community Cloud runs ONE
container for all visitors, so a shared store would mean the first person to
approve the queue leaves everyone after them looking at an empty dashboard.
Per-session temp directories are the only way to give each visitor the
populated dashboard the demo promises.
"""
import os
import sys
import tempfile

DEMO_ENV = "INTAKE_DEMO"
REPO_URL = "https://github.com/Lakshya2905/intake-agent"
DEFAULT_REVIEWER = "demo-visitor"


def is_demo():
    return os.environ.get(DEMO_ENV, "").strip().lower() in ("1", "true", "yes")


def default_reviewer():
    """Prefills the reviewer field in demo mode only. Outside the demo an
    empty field is the point: approving is supposed to require typing who you
    are."""
    return DEFAULT_REVIEWER if is_demo() else ""


def banner(st):
    """Shown above everything. States what this is before a visitor reads a
    single number off it."""
    if not is_demo():
        return
    st.warning(
        f"**Demo instance.** All data here is synthetic and generated at "
        f"startup. Your session has its own sandbox: approve, reject and "
        f"resolve freely, nothing is shared with other visitors and all state "
        f"resets when the app restarts. There is no authentication, so the "
        f"reviewer name is a label rather than an identity.\n\n"
        f"The demo is the doorway. The argument is the repository: three frozen "
        f"eval sets, an append-only record store, and a ship gate that runs in "
        f"CI on every push. [{REPO_URL}]({REPO_URL})")
    # The hosting platform picks the interpreter, and its build log is not
    # visible from here. Reporting it in the app makes the version a fact
    # anyone can read instead of something someone has to go and look up.
    st.caption(f"runtime: {runtime_version()}")


def runtime_version():
    return f"Python {sys.version.split()[0]}"


def session_sandbox(st):
    """A per-session store and ledger, seeded once. Returns (store, ledger).

    Keyed in st.session_state, which is per browser session, so two visitors
    in the same container never see each other's decisions.
    """
    if "demo_paths" not in st.session_state:
        root = tempfile.mkdtemp(prefix="intake-demo-")
        store = os.path.join(root, "records.db")
        ledger = os.path.join(root, "ledger.db")
        import demo_seed
        summary = demo_seed.seed(root, store, ledger)
        st.session_state.demo_paths = (store, ledger)
        st.session_state.demo_summary = summary
    return st.session_state.demo_paths
