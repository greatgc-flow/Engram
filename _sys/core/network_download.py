"""Bounded streaming for release downloads with a published byte count."""
import urllib.request


class TransferSizeError(ValueError):
    pass


def copy_exact(source, target, size):
    remaining = size
    while remaining:
        chunk = source.read(min(1 << 20, remaining))
        if not chunk:
            raise TransferSizeError("ended early")
        if len(chunk) > remaining:
            raise TransferSizeError("exceeded the published size")
        target.write(chunk)
        remaining -= len(chunk)
    if source.read(1):
        raise TransferSizeError("exceeded the published size")


def download_exact(url, target, size, *, redirects, user_agent):
    request = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.build_opener(redirects).open(request, timeout=30) as response:
        copy_exact(response, target, size)
