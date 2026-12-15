"""Install the pinned Moonshine Tiny English archive during image build."""
import hashlib
from pathlib import Path
import shutil
import sys
import tarfile

ROOT = "sherpa-onnx-moonshine-tiny-en-int8"
SHA256 = "d5fe6ec4334fef36255b2a4010412cad4c007e33103fec62fb5d17cad88086f2"
FILES = ("LICENSE", "preprocess.onnx", "encode.int8.onnx", "uncached_decode.int8.onnx",
         "cached_decode.int8.onnx", "tokens.txt")


def install(archive, dest):
    with archive.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA256:
            raise ValueError("Moonshine checksum mismatch")
        source.seek(0)
        dest.mkdir()
        with tarfile.open(fileobj=source, mode="r|bz2") as bundle:
            for entry in bundle:
                name = entry.name.removeprefix(ROOT + "/")
                if name in FILES and entry.name == ROOT + "/" + name and entry.isfile():
                    with (dest / name).open("xb") as output:
                        shutil.copyfileobj(bundle.extractfile(entry), output)
        if not all((dest / name).is_file() for name in FILES):
            raise ValueError("Incomplete Moonshine package")


if __name__ == "__main__":
    install(Path(sys.argv[1]), Path(sys.argv[2]))
