"""Keep the persisted stat names independent of the desktop language."""
from functools import lru_cache

from ok import og


@lru_cache(maxsize=1)
def _traditional():
    from opencc import OpenCC
    return OpenCC('s2tw')


def localize(text):
    locale = getattr(og.app, 'locale', None)
    name = locale.name() if hasattr(locale, 'name') else str(locale)
    return _traditional().convert(text) if name == 'zh_TW' else text
