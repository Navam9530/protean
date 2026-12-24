"""Publish a saved family to the user's own GitHub repo, as a stream.

Stages: check, repo, upload, commit, tag, topics, then `done` or `error`. One commit on top of
the repo's current head, never forced, so every earlier version stays in the history; the
version is also tagged. The family is replaced as a whole snapshot: a skill deleted here is
gone from the new commit but still in the old ones. Every publish leaves the repo with both
topics, `protean` and the marketplace's. A repo that has files but no family.json is never
pushed to, whatever its name: its files would be replaced.
"""

from collections.abc import AsyncGenerator

from protean import config
from protean.core.errors import (
    CONFLICT,
    NOT_FOUND,
    NOT_PROTEAN_REPO,
    REPO_NOT_FOUND,
    AppError,
)
from protean.core.sse import Event
from protean.family import published
from protean.github import repos
from protean.modules.publish import licenses, preflight, snapshot
from protean.modules.publish.schemas import PublishForm, PublishRequest


async def publish(name: str, req: PublishRequest) -> AsyncGenerator[Event]:
    folder = config.FAMILIES_DIR / name
    stage = ""

    def running(stage_id: str) -> Event:
        nonlocal stage
        stage = stage_id
        return "stage", {"id": stage_id, "state": "running"}

    try:
        yield running("check")
        family = preflight.check(name, folder)
        files = preflight.family_files(folder, family)
        yield "stage", {"id": "check", "state": "done", "note": f"{len(files)} files"}

        owner, repo_name = name.split("_", 1)
        yield running("repo")
        repo = await repos.get_repo(owner, repo_name)
        created = repo is None
        if repo is None:
            repo = await repos.create_repo(repo_name, req.description or "")
            note = "created"
        else:
            if config.PROTEAN_TOPIC not in repo.get("topics", []):
                # Made by another tool or by hand: the person chose to publish here, and the
                # topics are added at the end. But a publish replaces the repo's files with the family's,
                # so only a family repo (one with a family.json) is taken over, not an unrelated
                # repository that happens to have this name.
                _, tree = await repos.head(
                    owner, repo_name, repo["default_branch"], fresh=False
                )
                at_root = {
                    e["path"] for e in await repos.root_entries(owner, repo_name, tree)
                }
                if "family.json" not in at_root:
                    raise AppError(
                        409,
                        NOT_PROTEAN_REPO,
                        f"The repository {owner}/{repo_name} is not a family repository (it has "
                        "files but no family.json), so Protean will not replace them. Publish to "
                        "a repository of its own, or add a family.json to this one.",
                    )
            note = "found"
            if req.description is not None:
                await repos.set_description(owner, repo_name, req.description)
        owner = repo["owner"]["login"]  # the login's own spelling
        branch = repo["default_branch"]
        tag = f"v{family.family_version}"
        tagged = not created and await repos.tag_exists(owner, repo_name, tag)
        if tagged and published.version(name) != family.family_version:
            raise AppError(
                409,
                CONFLICT,
                f"Version {family.family_version} already exists in the repository (tag {tag}). "
                "Change the family version and save, then publish again.",
            )
        yield "stage", {"id": "repo", "state": "done", "note": note}

        yield running("upload")
        commit, head_tree = await repos.head(owner, repo_name, branch, fresh=created)
        remote = (
            [] if created else await repos.root_entries(owner, repo_name, head_tree)
        )
        extras = await snapshot.extras(req, folder, owner, remote)
        entries: list[dict] = []
        uploads = snapshot.upload(owner, repo_name, folder, files, extras)
        async for item in uploads:
            if isinstance(item, tuple):
                yield item
            else:
                entries = item
        yield "stage", {"id": "upload", "state": "done"}

        yield running("commit")
        tree = await repos.create_tree(owner, repo_name, entries)
        if tree == head_tree:
            note = "no changes"
        else:
            commit = await repos.create_commit(
                owner, repo_name, f"Publish v{family.family_version}", tree, commit
            )
            await repos.move_branch(owner, repo_name, branch, commit)
            note = commit[:7]
        yield "stage", {"id": "commit", "state": "done", "note": note}

        yield running("tag")
        # An existing tag here is this same version published before (a README or license
        # update): it stays where it is.
        if not tagged:
            await repos.create_tag(owner, repo_name, tag, commit)
        yield "stage", {"id": "tag", "state": "done", "note": tag}

        yield running("topics")
        topics: list[str] = [] if created else repo.get("topics", [])
        wanted = [config.PROTEAN_TOPIC, config.MARKETPLACE_TOPIC]
        merged = topics + [t for t in wanted if t not in topics]
        if merged != topics:
            await repos.set_topics(owner, repo_name, merged)
        yield "stage", {"id": "topics", "state": "done"}

        snapshot.remember(folder, extras, req)
        published.record(name, family.family_version, commit, req.description)
        yield (
            "done",
            {
                "url": repo["html_url"],
                "commit": commit,
                "tag": tag,
                "familyVersion": family.family_version,
            },
        )
    except AppError:
        if stage:
            yield "stage", {"id": stage, "state": "error"}
        raise


async def unpublish(name: str) -> None:
    """Take the repo out of the marketplace (remove the topic). Publishing again lists it.

    Nothing else changes: the repo and its history stay, and Protean never deletes a repo.
    """
    preflight.owned(name)
    owner, repo_name = name.split("_", 1)
    repo = await repos.get_repo(owner, repo_name)
    if repo is None:
        raise AppError(
            404, REPO_NOT_FOUND, f"{owner}/{repo_name} was not found on GitHub."
        )
    topics: list[str] = repo.get("topics", [])
    if config.PROTEAN_TOPIC not in topics:
        raise AppError(
            409,
            NOT_PROTEAN_REPO,
            f"The repository {owner}/{repo_name} was not published by Protean, so Protean "
            "will not change it.",
        )
    wanted = [t for t in topics if t != config.MARKETPLACE_TOPIC]
    if wanted != topics:
        await repos.set_topics(owner, repo_name, wanted)
    published.unlisted(name)


def form(name: str) -> PublishForm:
    """The README and license kind the saved family has now."""
    folder = config.FAMILIES_DIR / name
    if not (folder / "family.json").is_file():
        raise AppError(404, NOT_FOUND, f"There is no saved family named “{name}”.")
    return PublishForm(
        description=published.description(name),
        readme=licenses.read_readme(folder),
        license=licenses.read_license(folder),
    )
