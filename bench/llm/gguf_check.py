#!/usr/bin/env python3
"""Checks whether a GGUF file is complete: reads the header and the tensor descriptions, computes the
required size and compares it with the file size. Detects an interrupted download or quantization.

Usage: python3 bench/llm/gguf_check.py file.gguf [...]
Exit code: 0 — all complete, 1 — one of them truncated or damaged, 2 — cannot check
(e.g. unknown tensor type), but nothing indicates truncation.
"""
import os
import struct
import sys

# ggml_type -> (bytes per block, values per block)
TYPES = {0: (4, 1), 1: (2, 1), 2: (18, 32), 3: (20, 32), 6: (22, 32), 7: (24, 32), 8: (34, 32), 9: (36, 32),
         10: (84, 256), 11: (110, 256), 12: (144, 256), 13: (176, 256), 14: (210, 256), 15: (292, 256),
         16: (66, 256), 17: (74, 256), 18: (98, 256), 19: (50, 256), 20: (18, 32), 21: (110, 256),
         22: (82, 256), 23: (136, 256), 24: (1, 1), 25: (2, 1), 26: (4, 1), 27: (8, 1), 28: (8, 1),
         29: (56, 256), 30: (2, 1), 34: (54, 256), 35: (66, 256), 39: (17, 32)}
SCALARS = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}


class Truncated(Exception):
    pass


class Unknown(Exception):
    pass


def check(path):
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        def read(n):
            b = f.read(n)
            if len(b) < n:
                raise Truncated("file truncated in the header")
            return b

        def u32():
            return struct.unpack("<I", read(4))[0]

        def u64():
            return struct.unpack("<Q", read(8))[0]

        def string():
            return read(u64()).decode("utf-8", "replace")

        def value(t):
            if t in SCALARS:
                return read(SCALARS[t])
            if t == 8:
                return string()
            if t == 9:
                el_type, n = u32(), u64()
                if el_type in SCALARS:
                    f.seek(SCALARS[el_type] * n, 1)  # the numbers are not needed; the next read detects truncation
                    return None
                return [value(el_type) for _ in range(n)]
            raise Unknown(f"unknown value type {t}")

        if read(4) != b"GGUF":
            raise Truncated("not a GGUF file")
        u32()  # version
        n_tensors, n_keys = u64(), u64()
        alignment = 32
        for _ in range(n_keys):
            key, t = string(), u32()
            v = value(t)
            if key == "general.alignment" and t == 4:
                alignment = struct.unpack("<I", v)[0]
        end = 0
        for _ in range(n_tensors):
            string()
            dims = [u64() for _ in range(u32())]
            typ, offset = u32(), u64()
            if typ not in TYPES:
                raise Unknown(f"unknown tensor type {typ}")
            nbytes, block = TYPES[typ]
            n = 1
            for d in dims:
                n *= d
            end = max(end, offset + n // block * nbytes)
        start = f.tell()
        if start > size:
            raise Truncated("file truncated in the header")
    start += (-start) % alignment
    return start + end, size


def main():
    code = 0
    for p in sys.argv[1:]:
        try:
            required, size = check(p)
            if size < required:
                print(f"TRUNCATED {p}: {size / 1e9:.2f} of {required / 1e9:.2f} GB")
                code = 1
            else:
                print(f"OK        {p}: {size / 1e9:.2f} GB")
        except Truncated as e:
            print(f"TRUNCATED {p}: {e}")
            code = 1
        except (Unknown, OSError, ValueError, struct.error) as e:
            print(f"UNKNOWN   {p}: {e}")
            code = max(code, 2)
    return code


if __name__ == "__main__":
    sys.exit(main())
