"""The person using Protean: the local profile, and signing in and out with GitHub."""

from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from protean.core import profile
from protean.core.profile import Profile
from protean.core.sse import sse_response
from protean.modules.account import github_login as login

router = APIRouter(prefix="/profile", tags=["profile"])


@router.get("", response_model=Profile)
def get_profile() -> Profile:
    return profile.get()


@router.post("/skip-github", response_model=Profile)
def skip_github() -> Profile:
    """First-run choice: continue without GitHub, using the OS hostname as owner."""
    return profile.skip_github()


@router.post("/github/sign-in")
async def start_login() -> StreamingResponse:
    """Sign in with GitHub (Device Flow), streaming the progress.

    Events: `code` ({userCode, verificationUri, expiresIn}): show the person the code and send them
    to the address; then one `done` ({profile}) or one `error` (`already_signed_in`, `busy`,
    `github_unreachable`, `github_error`, `login_denied`, `login_expired`). The stream is the
    sign-in: closing it ends it.
    """
    # Step 2 of a sign-in (all the steps are listed in `github_login.py`)
    return sse_response(login.sign_in())


@router.post("/github/sign-out", response_model=Profile)
async def logout() -> Profile:
    """Delete the stored token and fall back to the local (hostname) profile."""
    return await login.logout()
