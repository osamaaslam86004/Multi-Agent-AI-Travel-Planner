"""
Global test configuration and fixtures for TravelBrain AI test suite.
"""

from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.fixture
def mock_db_cursor():
    cursor = AsyncMock()
    cursor.fetchone = AsyncMock(return_value=None)
    cursor.fetchall = AsyncMock(return_value=[])
    cursor.execute = AsyncMock(return_value=None)
    return cursor


@pytest.fixture
def mock_db_conn(mock_db_cursor):
    conn = AsyncMock()
    conn.cursor = MagicMock(return_value=mock_db_cursor)
    conn.commit = AsyncMock(return_value=None)
    conn.rollback = AsyncMock(return_value=None)
    return conn


@pytest.fixture
def mock_db_pool(mock_db_conn):
    pool = AsyncMock()
    pool.acquire = AsyncMock(return_value=mock_db_conn)
    pool.close = AsyncMock(return_value=None)
    return pool


@pytest.fixture
def mock_redis():
    client = AsyncMock()
    client.ping = AsyncMock(return_value=True)
    client.get = AsyncMock(return_value=None)
    client.set = AsyncMock(return_value=True)
    client.delete = AsyncMock(return_value=1)
    return client
