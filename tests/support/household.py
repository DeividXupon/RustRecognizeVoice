"""Synthetic fixtures for regional scenarios."""

import os
from contextlib import contextmanager
from tempfile import TemporaryDirectory
from typing import Iterator
from unittest.mock import patch
from xupon.bootstrap.regional import RegionalSettings, regional


@contextmanager
def preferences(**overrides: str) -> Iterator[RegionalSettings]:
    with TemporaryDirectory() as directory:
        env = {
            "XUPON_CONFIG_DIR": directory,
            **{f"XUPON_{k.upper()}": v for k, v in overrides.items()},
        }
        with patch.dict(os.environ, env, clear=True):
            regional.cache_clear()
            try:
                yield regional()
            finally:
                regional.cache_clear()
