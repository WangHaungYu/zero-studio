"""cloud_download 上層模組：雲端空間檔案、續傳下載、佇列、已下載標示。

子模組：resumable（續傳規則）、queue_store（佇列保存）、
tracker（已下載判定）、routes（HTTP 端點）。
routes 延遲載入：只用 resumable/queue_store 的測試不需要裝 FastAPI。
"""

__all__ = ["create_router"]


def __getattr__(name):
    if name == "create_router":
        from .routes import create_router
        return create_router
    raise AttributeError(name)
