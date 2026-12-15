import hashlib

from .io_throttle import throttled_read_chunks


def calculate_file_hash(file_path, block_size=65536, *, limiter=None, abort_check=None):
    """Calculate the SHA-256 hash of a file, with optional rate limiting."""
    hasher = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in throttled_read_chunks(
            f,
            chunk_size=block_size,
            limiter=limiter,
            abort_check=abort_check,
        ):
            hasher.update(chunk)
    return hasher.hexdigest()


def write_debug(message, channel="Debug", condition=True):
    """Print debug messages."""
    if condition:
        print(f"[{channel}] {message}")
