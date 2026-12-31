"""A small reader for server-sent events, the format of Wikimedia's stream."""

from collections.abc import Iterable, Iterator


def iter_event_data(chunks: Iterable[bytes]) -> Iterator[bytes]:
    """Yield the data of each event.

    An event is a few "name: value" lines closed by a blank line. Its data may span several
    lines. Comments (lines starting with a colon) and the other fields are not needed here.

    Works on bytes on purpose. Splitting text into lines also splits on characters such as U+2028,
    which can appear inside a page title and would cut an event in two.
    """
    buffer = b""
    data: list[bytes] = []
    for chunk in chunks:
        lines = (buffer + chunk).splitlines(keepends=True)
        # The last piece may be half a line, or a CR whose LF is still on its way: keep it back.
        buffer = lines.pop() if lines and not lines[-1].endswith(b"\n") else b""
        for line in lines:
            line = line.rstrip(b"\r\n")
            if line.startswith(b"data:"):
                data.append(line.removeprefix(b"data:").removeprefix(b" "))
            elif not line and data:
                yield b"\n".join(data)
                data = []
    # An event still open when the stream closes is incomplete, so it is dropped.
