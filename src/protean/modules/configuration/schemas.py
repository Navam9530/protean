from protean.core.schemas import CamelModel


class UsageOut(CamelModel):
    """Where a connection is used, for the confirmation before it is removed: by name, how many
    agents rely on it directly, and (only when it is the default) how many more inherit it because
    they have none of their own."""

    direct: dict[str, int]
    via_default: dict[str, int]
