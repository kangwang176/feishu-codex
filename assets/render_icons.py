"""Regenerate the checked-in Windows assets. Development only, requires resvg-py 0.6.0."""
from pathlib import Path
import struct

import resvg_py


def main():
    source = Path(__file__).with_name("feishu-codex.svg")
    svg = source.read_text(encoding="utf-8")

    def render(size):
        return resvg_py.svg_to_bytes(svg_string=svg, width=size, height=size)

    source.with_suffix(".png").write_bytes(render(512))
    sizes = (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)
    header = struct.pack("<HHH", 0, 1, len(sizes))
    payload = bytearray()
    for size in sizes:
        # ICO uses zero for 256px. Rasterize every size from the vector source.
        png = render(size)
        offset = 6 + 16 * len(sizes) + len(payload)
        header += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(png), offset)
        payload.extend(png)
    source.with_suffix(".ico").write_bytes(header + payload)


if __name__ == "__main__":
    main()
