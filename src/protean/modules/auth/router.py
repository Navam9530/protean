from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from protean.core.sse import sse_response
from protean.identity.profile import Profile
from protean.modules.auth import login

router = APIRouter(prefix="/auth/github", tags=["auth"])


@router.post("/device")
async def start_login() -> StreamingResponse:
    """Sign in with GitHub (Device Flow), streaming the progress.

    Events: `code` ({userCode, verificationUri, expiresIn}): show the person the code and send them
    to the address; then one `done` ({profile}) or one `error` (`already_signed_in`, `busy`,
    `github_unreachable`, `github_error`, `login_denied`, `login_expired`). The stream is the
    sign-in: closing it ends it.
    """
    # Step 2 of a sign-in (all the steps are listed in `login.py`)
    return sse_response(login.sign_in())


@router.post("/logout", response_model=Profile)
async def logout() -> Profile:
    """Delete the stored token and fall back to the local (hostname) profile."""
    return await login.logout()
