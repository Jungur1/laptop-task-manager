# -*- coding: utf-8 -*-
"""Apple Liquid Glass 스타일의 멀티 해상도 앱 아이콘(app.ico / app.png) 생성기."""

from __future__ import annotations

import math
from pathlib import Path
from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


def _squircle_mask(size: int, radius: int) -> Image.Image:
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=255)
    return mask


def generate_icon(out_dir: Path = ASSETS) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    # 512px 고해상도로 그린 뒤 안티앨리어싱 다운샘플링
    S = 512
    pad = 24
    inner = S - pad * 2
    radius = int(inner * 0.245)

    canvas = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # 1. 부드러운 바닥 드롭 섀도우
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sdraw = ImageDraw.Draw(shadow)
    sdraw.rounded_rectangle(
        (pad + 6, pad + 18, S - pad - 6, S - pad + 4),
        radius=radius,
        fill=(15, 45, 95, 78),
    )
    shadow = shadow.filter(ImageFilter.GaussianBlur(14))
    canvas.alpha_composite(shadow)

    # 2. 리퀴드 글래스 메인 그라데이션 (사파이어 블루 → 아이스 시안 → 딥 코발트)
    grad = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    px = grad.load()
    for y in range(inner):
        fy = y / (inner - 1)
        for x in range(inner):
            fx = x / (inner - 1)
            # 대각선 + 방사형 광택 블렌드
            d = math.hypot(fx - 0.25, fy - 0.2)
            glow = max(0.0, 1.0 - d * 1.15)
            r = int(20 + 70 * (1 - fy) * 0.5 + 115 * glow)
            g = int(112 + 95 * (1 - fx * 0.45 - fy * 0.35) + 52 * glow)
            b = int(222 + 33 * (1 - fy * 0.3))
            px[x, y] = (min(255, r), min(255, g), min(255, b), 255)

    mask = _squircle_mask(inner, radius)
    body = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    body.paste(grad, (0, 0), mask)

    # 3. 상단 리퀴드 글래스 스페큘러(유리 반사광) 하이라이트
    spec = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    sp_draw = ImageDraw.Draw(spec)
    sp_draw.ellipse(
        (-int(inner * 0.15), -int(inner * 0.38), int(inner * 1.15), int(inner * 0.52)),
        fill=(255, 255, 255, 84),
    )
    spec = spec.filter(ImageFilter.GaussianBlur(18))
    spec_clipped = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    spec_clipped.paste(spec, (0, 0), mask)
    body.alpha_composite(spec_clipped)

    # 4. 하단 미세 청록 리플렉션
    rim_glow = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    rg_draw = ImageDraw.Draw(rim_glow)
    rg_draw.ellipse(
        (int(inner * 0.15), int(inner * 0.68), int(inner * 1.1), int(inner * 1.25)),
        fill=(145, 245, 255, 68),
    )
    rim_glow = rim_glow.filter(ImageFilter.GaussianBlur(24))
    rg_clipped = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    rg_clipped.paste(rim_glow, (0, 0), mask)
    body.alpha_composite(rg_clipped)

    # 5. 유리 내부 테두리 하이라이트
    border = Image.new("RGBA", (inner, inner), (0, 0, 0, 0))
    bdraw = ImageDraw.Draw(border)
    bdraw.rounded_rectangle(
        (3, 3, inner - 4, inner - 4),
        radius=radius - 2,
        outline=(255, 255, 255, 145),
        width=5,
    )
    body.alpha_composite(border)

    canvas.alpha_composite(body, (pad, pad))

    # 6. 중앙 프로스티드 글래스 카드 2겹 + 완료 체크/대시보드 심볼
    glyph = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gdraw = ImageDraw.Draw(glyph)

    # 뒤쪽 반투명 카드
    gdraw.rounded_rectangle(
        (132, 128, 384, 342),
        radius=38,
        fill=(255, 255, 255, 62),
        outline=(255, 255, 255, 130),
        width=4,
    )
    # 앞쪽 프로스티드 화이트 유리 카드
    gdraw.rounded_rectangle(
        (110, 166, 366, 382),
        radius=38,
        fill=(255, 255, 255, 218),
        outline=(255, 255, 255, 255),
        width=4,
    )

    # 카드 안 상태 도트 + 진행 바 2줄
    gdraw.ellipse((146, 206, 174, 234), fill=(14, 165, 233, 255))
    gdraw.rounded_rectangle((192, 210, 326, 230), radius=10, fill=(30, 64, 128, 175))
    gdraw.ellipse((146, 258, 174, 286), fill=(34, 197, 94, 255))
    gdraw.rounded_rectangle((192, 262, 294, 282), radius=10, fill=(30, 64, 128, 115))
    gdraw.rounded_rectangle((146, 314, 254, 334), radius=10, fill=(30, 64, 128, 80))

    # 우하단 완료 체크 유리 배지
    gdraw.ellipse(
        (308, 294, 412, 398),
        fill=(16, 185, 129, 245),
        outline=(255, 255, 255, 245),
        width=7,
    )
    # 체크마크
    gdraw.line(
        [(338, 348), (355, 366), (386, 328)],
        fill=(255, 255, 255, 255),
        width=13,
        joint="curve",
    )

    canvas.alpha_composite(glyph)

    png_path = out_dir / "app.png"
    ico_path = out_dir / "app.ico"
    canvas.resize((256, 256), Image.Resampling.LANCZOS).save(png_path, format="PNG")
    canvas.save(
        ico_path,
        format="ICO",
        sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    return ico_path, png_path


if __name__ == "__main__":
    ico, png = generate_icon()
    print(f"Generated: {ico} ({ico.stat().st_size} bytes), {png} ({png.stat().st_size} bytes)")
