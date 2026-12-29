from collections.abc import Generator, Iterable
from contextlib import contextmanager
import json
import os
from typing import Any

import click

from ethstaker_deposit.utils.file_handling import (
    sensitive_opener,
)
from ethstaker_deposit.utils.intl import load_text


def delete_files(paths: Iterable[str]) -> None:
    '''
    Deletes the output files at `paths`, whose check failed, and says so for each. Those that do not exist are skipped.
    '''
    for path in paths:
        if not os.path.lexists(path):
            continue
        try:
            os.chmod(path, 0o600)  # Windows does not delete a read-only file
            os.remove(path)
            message = load_text(['msg_deleted'], func='delete_unless_verified')
        except OSError:
            message = load_text(['msg_not_deleted'], func='delete_unless_verified')
        click.echo('\n' + message.format(path=path), err=True)


@contextmanager
def delete_unless_verified(*paths: str | None) -> Generator[None, None, None]:
    '''
    Deletes the signed output files at `paths` if their verification in this context fails or is interrupted, so that
    nobody submits one that failed, or takes it for the good one after a retry. For keystores, never use this: they
    can take hours to build.
    '''
    try:
        yield
    except BaseException:
        delete_files(path for path in paths if path is not None)
        raise


def _export_json(folder: str, timestamp: float, prefix: str, data: list[dict[str, Any]]) -> str:
    file_folder = os.path.join(folder, f'{prefix}-{int(timestamp)}.json')
    with open(file_folder, 'w', encoding='utf-8', opener=sensitive_opener) as f:
        json.dump(data, f, default=lambda x: x.hex())
    return file_folder


def export_deposit_data_json(folder: str, timestamp: float, deposit_data: list[dict[str, Any]]) -> str:
    return _export_json(folder, timestamp, 'bls_deposit_data', deposit_data)


def export_builder_deposit_data_json(folder: str, timestamp: float,
                                     builder_deposit_data: list[dict[str, Any]]) -> str:
    return _export_json(folder, timestamp, 'builder_deposit_data', builder_deposit_data)


def export_pq_registration_data_json(folder: str, timestamp: float,
                                     pq_registration_data: list[dict[str, Any]]) -> str:
    return _export_json(folder, timestamp, 'pq_registration_data', pq_registration_data)
