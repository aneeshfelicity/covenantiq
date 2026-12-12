from backend.app.observability import langfuse_client


def init_observability() -> dict:
    lf = langfuse_client.init() is not None
    return {"langfuse": lf}
