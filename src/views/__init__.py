"""按需导入公开组件，避免启动时加载未使用的功能。"""

from importlib import import_module

_EXPORTS = {
    'MainView': ('views.main_view', 'MainView'),
    'SettingsView': ('views.settings_view', 'SettingsView'),
    'RecommendationsView': ('views.recommendations_view', 'RecommendationsView'),
    'ImageView': ('views.image', 'ImageView'),
    'MediaView': ('views.media', 'MediaView'),
    'DevToolsView': ('views.dev_tools', 'DevToolsView'),
}

__all__ = list(_EXPORTS)

def __getattr__(name):
    if name not in _EXPORTS:
        raise AttributeError(f"{__name__!r} has no attribute {name!r}")
    module, attribute = _EXPORTS[name]
    value = getattr(import_module(module, __name__), attribute)
    globals()[name] = value
    return value
