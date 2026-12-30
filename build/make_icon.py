# -*- coding: utf-8 -*-
"""从插画生成 Talon 的应用图标（多尺寸 ICO，透明背景）。

用法：
    python build/make_icon.py [源图路径]

依赖 Pillow（仅打包时用，程序本身不依赖）。

源图是 JPEG（没有 alpha 通道），背景为纯黑。这里把黑色背景按亮度
转成 alpha：黑 -> 全透明，角色和红色光效 -> 不透明，边缘做柔和过渡。
整张插画等比缩放进方形，不裁切，也不补任何背景色。
"""
import os
import sys

from PIL import Image

SIZES = (256, 128, 64, 48, 32, 16)

DEFAULT_SRC = r"D:\图片\夜中血影.jpeg"
OUT_DIR = os.path.dirname(os.path.abspath(__file__))


def cutout_black(im: Image.Image) -> Image.Image:
    """把纯黑背景抠成透明，保留亮色主体，边缘按亮度做柔和 alpha。"""
    rgb = im.convert("RGB")
    w, h = rgb.size
    px = rgb.load()
    out = Image.new("RGBA", (w, h))
    op = out.load()
    for y in range(h):
        for x in range(w):
            r, g, b = px[x, y]
            # 用最亮通道当"亮度"，黑色=0，发光处接近255
            lum = max(r, g, b)
            # 阈值：很暗的像素透明，亮的全不透明，中间平滑过渡
            if lum <= 8:
                a = 0
            elif lum >= 48:
                a = 255
            else:
                a = int((lum - 8) / 40 * 255)
            op[x, y] = (r, g, b, a)
    return out


def main() -> int:
    src = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_SRC
    if not os.path.exists(src):
        print(f"找不到源图：{src}")
        return 1

    im = Image.open(src).convert("RGB")
    w, h = im.size
    side = max(w, h)

    # 先抠黑底，再等比铺进透明方形（不裁切、不补背景）
    cut = cutout_black(im)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.alpha_composite(cut, ((side - w) // 2, (side - h) // 2))

    # 各尺寸单独缩放，边缘比从 256 一路缩下来干净
    frames = [canvas.resize((s, s), Image.LANCZOS) for s in SIZES]

    ico = os.path.join(OUT_DIR, "app.ico")
    frames[0].save(ico, format="ICO",
                   sizes=[(s, s) for s in SIZES],
                   append_images=frames[1:])

    # 预览：一张透明 PNG + 一张放在深色底上的效果图
    frames[0].save(os.path.join(OUT_DIR, "app_256.png"))
    preview = Image.new("RGBA", (256, 256), (45, 45, 50, 255))
    preview.alpha_composite(frames[0])
    preview.convert("RGB").save(os.path.join(OUT_DIR, "app_preview.png"))

    print(f"源图 {src} {im.size} -> 透明方形 {side}x{side}（整图不裁切）")
    print(f"输出 {ico}  {os.path.getsize(ico)} bytes  尺寸 {SIZES}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
