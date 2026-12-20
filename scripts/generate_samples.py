import argparse
import subprocess
from pathlib import Path


def generate_samples(root: Path, runner=subprocess.run) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for channel, color in (("My", "blue"), ("Kids", "green"), ("Relax", "purple")):
        folder = root / channel
        folder.mkdir(parents=True, exist_ok=True)
        for index in range(2):
            output = folder / f"sample-{index + 1}.mp4"
            runner(
                [
                    "ffmpeg",
                    "-y",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc2=size=640x360:rate=25",
                    "-f",
                    "lavfi",
                    "-i",
                    f"sine=frequency={440 + index * 110}",
                    "-t",
                    "3",
                    "-vf",
                    f"drawbox=c={color}:t=fill,drawtext=text='{channel} {index + 1}':fontcolor=white:fontsize=36:x=20:y=20",
                    "-c:v",
                    "libx264",
                    "-c:a",
                    "aac",
                    "-shortest",
                    str(output),
                ],
                check=True,
            )
    return root


def main():
    parser = argparse.ArgumentParser(description="Generate six local IPTV test clips")
    parser.add_argument("root", nargs="?", type=Path, default=Path("samples/media"))
    args = parser.parse_args()
    print(generate_samples(args.root).resolve())


if __name__ == "__main__":
    main()
