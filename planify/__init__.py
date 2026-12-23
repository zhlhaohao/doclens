"""重构的代理系统

具有分离关注点的模块化代理系统。
原始实现：agents/s_full.py
"""

__version__ = "1.2.47.dev16"


def get_version() -> str:
    """包版本号（公开接口，供宿主的「关于」页显示）。

    直接返回源码常量 ``__version__``（与 pyproject ``version = {attr = ...}``
    同源，发版时即为分发版本）。不读 importlib.metadata：editable 安装的
    元数据停留在首次 ``pip install -e`` 时的版本，源码 bump 后不跟随，
    会显示过期版本号。
    """
    return __version__
