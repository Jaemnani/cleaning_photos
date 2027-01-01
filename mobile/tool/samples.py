"""시뮬레이터 사진첩에 넣을 사진: 비슷한 세 장(점점 흐림)과 서로 다른 두 장."""
import random
import sys
from pathlib import Path

from PIL import Image, ImageFilter

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)


def scene(seed):
    r = random.Random(seed)
    im = Image.new("RGB", (12, 9))
    im.putdata([tuple(r.randrange(20, 235) for _ in range(3)) for _ in range(108)])
    return im.resize((1600, 1200), Image.Resampling.NEAREST)


def save(name, im, when):
    exif = Image.Exif()
    exif.get_ifd(0x8769)[0x9003] = when
    im.save(out / name, quality=90, exif=exif)


for i in range(3):
    save(f"a{i}.jpg", scene(1).filter(ImageFilter.GaussianBlur(i * 6)), f"2024:05:01 10:00:0{i}")
save("b.jpg", scene(2), "2024:05:01 12:00:00")
save("c.jpg", scene(3), "2024:05:01 15:00:00")
