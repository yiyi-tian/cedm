"""Configuration shared by standalone TCP integration suites."""
import os


def reactor_threads():
    return int(os.environ.get('RPS_TEST_THREADS', '1'))


def reactor_config():
    return f'reactor_threads = {reactor_threads()}\n'


def expected_threads():
    count = reactor_threads()
    return 1 if count == 1 else count + 1
