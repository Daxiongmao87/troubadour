"""A bounded, owner-scoped Markdown briefing in each project's sandbox."""

from contextlib import contextmanager
import os
import stat
import uuid

from . import config
from .storage.base import StoreError

_ORIGINAL = "AGENTS.md"
_PROPOSAL = "AGENTS.proposed.md"
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK


def sandbox_path(project_id, proposal=False):
    """Address of the live or proposed brief within the worker's sandbox."""
    return f"/config/projects/{int(project_id)}/{_PROPOSAL if proposal else _ORIGINAL}"


@contextmanager
def _folder(user_id, project_id, *, create=False):
    # Sandbox files can change independently of the server. Pin each directory
    # to its descriptor so links cannot turn a brief read into a host read.
    root = os.open(config.SANDBOX_ROOT, _DIR_FLAGS)
    opened = [root]
    try:
        for name in (str(int(user_id)), "config", "projects", str(int(project_id))):
            if create and len(opened) >= 3:
                try:
                    os.mkdir(name, mode=0o755, dir_fd=opened[-1])
                except FileExistsError:
                    pass
            opened.append(os.open(name, _DIR_FLAGS, dir_fd=opened[-1]))
        yield opened[-1]
    finally:
        for fd in reversed(opened):
            os.close(fd)


def read(user_id, project_id, *, proposal=False, metadata=False):
    """Read a regular file only, with a separately reported byte cap."""
    name = _PROPOSAL if proposal else _ORIGINAL
    result = {"text": "", "bytes": 0, "truncated": False}
    try:
        with _folder(user_id, project_id) as directory:
            fd = os.open(name, _READ_FLAGS, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode):
                    return result
                result["bytes"] = info.st_size
                if not metadata:
                    data = stream.read(config.PROJECT_BRIEF_MAX_BYTES + 1)
                    result["truncated"] = len(data) > config.PROJECT_BRIEF_MAX_BYTES
                    result["text"] = data[:config.PROJECT_BRIEF_MAX_BYTES].decode(
                        "utf-8", errors="replace")
    except OSError:
        pass
    return result


def create(user_id, project_id, text, *, proposal=False):
    """Publish a new briefing or refresh proposal without replacing a file."""
    if not isinstance(text, str) or not text.strip():
        raise StoreError("write a briefing based on the actual project files")
    body = text.encode("utf-8")
    if len(body) > config.PROJECT_BRIEF_MAX_BYTES:
        raise StoreError(f"brief must fit within {config.PROJECT_BRIEF_MAX_BYTES} bytes")
    name = _PROPOSAL if proposal else _ORIGINAL
    pending = f".brief-{uuid.uuid4().hex}"
    try:
        with _folder(user_id, project_id, create=True) as directory:
            fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                         0o644, dir_fd=directory)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(body)
                os.link(pending, name, src_dir_fd=directory, dst_dir_fd=directory,
                        follow_symlinks=False)
            finally:
                os.unlink(pending, dir_fd=directory)
    except FileExistsError:
        raise StoreError("a brief already exists; preserve it and propose a refresh") from None
    except OSError:
        raise StoreError("the project's briefing folder is unavailable") from None


def context(brief):
    """Format the newest brief for this call only."""
    if not brief["text"]:
        return ""
    tail = "\n[project briefing truncated]" if brief["truncated"] else ""
    return "## Project brief\n" + brief["text"] + tail


def bootstrap(project_id):
    """Tell a new worker what to establish before beginning project work."""
    return (
        f"Create the project briefing first at {sandbox_path(project_id)}. "
        "Use read-only tools to inspect the project scope, existing instructions, "
        "manifests, CI and test runners. Write the observed paths, runnable build "
        "and verification commands, conventions and scope using project.brief.write. "
        "Do not invent missing facts. After saving the briefing, continue the work.\n"
    )


def refresh_note(project_id):
    """Request a separate refresh proposal, keeping the live briefing."""
    return (
        f"Refresh the project briefing at {sandbox_path(project_id)}. Read what is "
        "already there and inspect the evidence again. Summarize the changes as a "
        "proposal using project.brief.write with proposal=true. Preserve existing "
        "owner and worker edits in the live briefing."
    )
