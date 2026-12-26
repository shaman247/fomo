#!/usr/bin/env python3
"""Generate the Android, iOS and web app icons from the logo.

The only source is src/images/torch.svg. It is drawn by headless Chromium, so
every icon shows exactly what the site shows, and written to:

  Android:
  - mobile/android/app/src/main/res/drawable/ic_launcher_foreground.xml
    (the adaptive icon's foreground, as vector paths)
  - mobile/android/play-store-icon.png     512x512 opaque PNG (Play listing icon:
    full square, no rounded corners/shadow -- Google Play applies those)
  - mobile/android/app/src/main/res/mipmap-*/ic_launcher.webp        (rounded square)
  - mobile/android/app/src/main/res/mipmap-*/ic_launcher_round.webp  (circle)

  iOS (single-size 1024x1024 asset-catalog variants; the system masks corners):
  - AppIcon.appiconset/icon-1024.png        any/light: opaque, alpha stripped
  - AppIcon.appiconset/icon-1024-dark.png   dark: transparent bg, colored torch
  - AppIcon.appiconset/icon-1024-tinted.png tinted: transparent bg, grayscale torch
  plus the matching Contents.json.

  Web (home-screen / install icons; build.js links them and lists them in the
  generated manifest.webmanifest):
  - src/images/apple-touch-icon.png         180x180 opaque (iOS masks corners)
  - src/images/app-icon-192.png, -512.png   rounded square on transparency
                                            (manifest purpose "any")
  - src/images/app-icon-maskable-512.png    full-bleed opaque, torch inside the
                                            maskable safe-zone circle

Usage: ./venv/bin/python scripts/generate_app_icons.py
"""
import io
import json
import math
import os
import re
import xml.etree.ElementTree as ET

import numpy as np
from PIL import Image, ImageDraw
from playwright.sync_api import sync_playwright
from svgpathtools import Arc, CubicBezier, Line, QuadraticBezier, parse_path
from svgpathtools.path import transform

ROOT = os.path.join(os.path.dirname(__file__), '..')
LOGO = os.path.join(ROOT, 'src/images/torch.svg')
FOREGROUND_XML = os.path.join(
    ROOT, 'mobile/android/app/src/main/res/drawable/ic_launcher_foreground.xml')
RES_DIR = os.path.join(ROOT, 'mobile/android/app/src/main/res')
PLAY_ICON = os.path.join(ROOT, 'mobile/android/play-store-icon.png')
APPICONSET = os.path.join(
    ROOT, 'mobile/ios/fomo/fomo/Assets.xcassets/AppIcon.appiconset')
WEB_IMAGES = os.path.join(ROOT, 'src/images')

BACKGROUND = '#1A1A2E'  # matches drawable/ic_launcher_background.xml
SUPERSAMPLE = 4
TORCH_FRAC = 0.75  # torch height as a fraction of the icon (Play keyline grid)
# Maskable icons may be cropped to a circle of 80% diameter.
MASKABLE_TORCH_FRAC = 0.7
MASKABLE_SAFE_RADIUS = 0.40
# The adaptive icon is 108dp square; launchers show at most its middle 72dp and
# never crop inside a circle of 66dp.
ADAPTIVE, ADAPTIVE_SHOWN, ADAPTIVE_SAFE_RADIUS = 108, 72, 33
ADAPTIVE_TORCH_HEIGHT = 59.5

SVG_NS = '{http://www.w3.org/2000/svg}'
# Legacy (pre-adaptive) mipmap densities: unused at minSdk 26 but kept in sync
# with the adaptive icon so nothing stale ships in the APK.
DENSITIES = {'mdpi': 48, 'hdpi': 72, 'xhdpi': 96, 'xxhdpi': 144, 'xxxhdpi': 192}


def matrix(value):
    """The 3x3 matrix of an SVG transform attribute (translate, rotate, scale)."""
    m = np.identity(3)
    for name, args in re.findall(r'(\w+)\(([^)]*)\)', value or ''):
        v = [float(x) for x in re.split(r'[\s,]+', args.strip())]
        if name == 'translate':
            step = [[1, 0, v[0]], [0, 1, v[1] if len(v) > 1 else 0], [0, 0, 1]]
        elif name == 'scale':
            step = [[v[0], 0, 0], [0, v[-1], 0], [0, 0, 1]]
        elif name == 'rotate' and len(v) == 1:
            c, s = math.cos(math.radians(v[0])), math.sin(math.radians(v[0]))
            step = [[c, -s, 0], [s, c, 0], [0, 0, 1]]
        else:
            raise ValueError(f'unsupported transform in {LOGO}: {name}({args})')
        m = m @ np.array(step)
    return m


def load_shapes():
    """Return the logo's paths in drawing order, with all transforms applied:
    [{path, fill, stroke, width, cap, join}] (fill or stroke may be None)."""
    shapes = []

    def walk(el, m):
        m = m @ matrix(el.get('transform'))
        if el.tag == SVG_NS + 'path':
            color = {k: None if el.get(k, 'none') == 'none' else el.get(k) for k in ('fill', 'stroke')}
            path = parse_path(el.get('d'))
            shapes.append({
                'path': transform(path, m), **color,
                'width': float(el.get('stroke-width', 1)) * math.sqrt(abs(np.linalg.det(m[:2, :2]))),
                'cap': el.get('stroke-linecap', 'butt'), 'join': el.get('stroke-linejoin', 'miter')})
        elif el.tag not in (SVG_NS + 'svg', SVG_NS + 'g'):
            raise ValueError(f'unsupported element in {LOGO}: {el.tag}')
        for child in el:
            walk(child, m)

    walk(ET.parse(LOGO).getroot(), np.identity(3))
    return shapes


def outline_points(shapes):
    """Points along every edge the torch draws, half a stroke width out."""
    points = []
    for shape in shapes:
        reach = shape['width'] / 2 if shape['stroke'] else 0
        for seg in shape['path']:
            for t in np.linspace(0, 1, 9):
                z = seg.point(t)
                points += [z + reach * complex(math.cos(a), math.sin(a)) for a in np.linspace(0, 2 * math.pi, 9)] if reach else [z]
    return np.array(points)


class Torch:
    """The logo and its bounds; placed so that its box is centered."""
    def __init__(self, page):
        self.page, self.shapes = page, load_shapes()
        self.points = outline_points(self.shapes)
        x, y = self.points.real, self.points.imag
        self.height = y.max() - y.min()
        self.center = complex((x.min() + x.max()) / 2, (y.min() + y.max()) / 2)
        with open(LOGO, encoding='utf-8') as f:
            self.markup = re.search(r'<svg[^>]*>(.*)</svg>', f.read(), re.S).group(1)

    def radius(self, frac):
        """Distance of the farthest point from the center, for a torch of height frac."""
        return np.abs(self.points - self.center).max() / self.height * frac


def to_gray(color):
    """Rec. 709 luminance of a #RRGGBB fill, as a gray hex color."""
    r, g, b = (int(color[i:i + 2], 16) for i in (1, 3, 5))
    y = round(0.2126 * r + 0.7152 * g + 0.0722 * b)
    return f'#{y:02X}{y:02X}{y:02X}'


def render_torch(size, torch_frac, torch, background=BACKGROUND, color_fn=None):
    """Render the torch centered at torch_frac of canvas height; supersampled.

    background=None leaves the canvas transparent; color_fn remaps the colors.
    """
    ss = size * SUPERSAMPLE if size <= 512 else size * 2
    box = torch.height / torch_frac  # side of the canvas in the logo's units
    x, y = torch.center.real - box / 2, torch.center.imag - box / 2
    markup = torch.markup
    if color_fn:
        markup = re.sub(r'#[0-9a-fA-F]{6}\b', lambda m: color_fn(m.group(0)), markup)
    fill = f'<rect x="{x}" y="{y}" width="{box}" height="{box}" fill="{background}"/>' if background else ''
    torch.page.set_viewport_size({'width': ss, 'height': ss})
    torch.page.set_content(
        '<style>*{margin:0}svg{display:block}</style>'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{ss}" height="{ss}" viewBox="{x} {y} {box} {box}">{fill}{markup}</svg>')
    img = Image.open(io.BytesIO(torch.page.screenshot(omit_background=True))).convert('RGBA')
    return img.resize((size, size), Image.LANCZOS)


def path_data(path):
    """An svgpathtools path as VectorDrawable pathData."""
    def number(v):
        text = f'{v:.2f}'.rstrip('0').rstrip('.')
        return '0' if text == '-0' else text

    def pair(z):
        return f'{number(z.real)},{number(z.imag)}'

    out = []
    for sub in path.continuous_subpaths():
        out.append('M' + pair(sub[0].start))
        for seg in sub:
            if isinstance(seg, Line):
                out.append('L' + pair(seg.end))
            elif isinstance(seg, CubicBezier):
                out.append('C' + ' '.join(pair(z) for z in (seg.control1, seg.control2, seg.end)))
            elif isinstance(seg, QuadraticBezier):
                out.append('Q' + ' '.join(pair(z) for z in (seg.control, seg.end)))
            elif isinstance(seg, Arc):
                out.append(f'A{pair(seg.radius)} {number(seg.rotation)} {int(seg.large_arc)},{int(seg.sweep)} {pair(seg.end)}')
        if sub.isclosed():
            out.append('Z')
    return ''.join(out)


def write_foreground(torch):
    """The torch as the adaptive icon's foreground vector."""
    scale = ADAPTIVE_TORCH_HEIGHT / torch.height
    middle = ADAPTIVE / 2
    m = np.array([[scale, 0, middle - torch.center.real * scale],
                  [0, scale, middle - torch.center.imag * scale], [0, 0, 1]])
    lines = ['<?xml version="1.0" encoding="utf-8"?>',
             '<!-- Generated from src/images/torch.svg by scripts/generate_app_icons.py. -->',
             '<vector xmlns:android="http://schemas.android.com/apk/res/android"',
             f'    android:width="{ADAPTIVE}dp"', f'    android:height="{ADAPTIVE}dp"',
             f'    android:viewportWidth="{ADAPTIVE}"', f'    android:viewportHeight="{ADAPTIVE}">']
    for shape in torch.shapes:
        lines.append('    <path')
        if shape['fill']:
            lines.append(f'        android:fillColor="{shape["fill"].upper()}"')
        if shape['stroke']:
            lines += [f'        android:strokeColor="{shape["stroke"].upper()}"',
                      f'        android:strokeWidth="{shape["width"] * scale:.3f}"',
                      f'        android:strokeLineCap="{shape["cap"]}"',
                      f'        android:strokeLineJoin="{shape["join"]}"']
        lines.append(f'        android:pathData="{path_data(transform(shape["path"], m))}"/>')
    with open(FOREGROUND_XML, 'w', encoding='utf-8') as f:
        f.write('\n'.join(lines + ['</vector>', '']))
    print(f'wrote {os.path.relpath(FOREGROUND_XML, ROOT)} ({len(torch.shapes)} paths)')


def mask_shape(img, shape):
    """Apply a rounded-square or circular alpha mask (for legacy launcher icons)."""
    size = img.size[0]
    mask = Image.new('L', (size * SUPERSAMPLE,) * 2, 0)
    d = ImageDraw.Draw(mask)
    full = size * SUPERSAMPLE - 1
    if shape == 'circle':
        d.ellipse([0, 0, full, full], fill=255)
    else:
        d.rounded_rectangle([0, 0, full, full], radius=int(full * 0.18), fill=255)
    img = img.copy()
    img.putalpha(mask.resize((size, size), Image.LANCZOS))
    return img


def generate_android(torch):
    write_foreground(torch)

    # Play Store listing icon: 512px full square, opaque, torch on the vertical
    # keyline (75% of icon height), no rounding/shadow (Google Play adds them).
    # 32-bit PNG per spec: keep the (fully opaque) alpha channel.
    icon = render_torch(512, TORCH_FRAC, torch)
    icon.save(PLAY_ICON, 'PNG')
    print(f'wrote {os.path.relpath(PLAY_ICON, ROOT)} '
          f'({os.path.getsize(PLAY_ICON) // 1024}KB)')

    # Legacy mipmaps: match the adaptive icon's look (torch fills the same
    # fraction of the visible area as the 108dp foreground does after the
    # 72dp mask crop).
    torch_frac = ADAPTIVE_TORCH_HEIGHT / ADAPTIVE_SHOWN
    for density, size in DENSITIES.items():
        base = render_torch(size, torch_frac, torch)
        for name, shape in (('ic_launcher', 'square'), ('ic_launcher_round', 'circle')):
            out = os.path.join(RES_DIR, f'mipmap-{density}', f'{name}.webp')
            mask_shape(base, shape).save(out, 'WEBP', lossless=True)
        print(f'wrote mipmap-{density} ({size}px)')


def generate_ios(torch):
    variants = [
        # (filename, appearance) -- appearance None = any/light
        ('icon-1024.png', None),
        ('icon-1024-dark.png', 'dark'),
        ('icon-1024-tinted.png', 'tinted'),
    ]
    for filename, appearance in variants:
        if appearance is None:
            # App Store icon: opaque, no alpha channel allowed.
            img = render_torch(1024, TORCH_FRAC, torch).convert('RGB')
        elif appearance == 'dark':
            # System supplies the dark backdrop; ship glyph on transparency.
            img = render_torch(1024, TORCH_FRAC, torch, background=None)
        else:
            # Tinted: grayscale glyph on transparency; system applies the tint.
            img = render_torch(1024, TORCH_FRAC, torch, background=None,
                               color_fn=to_gray)
        img.save(os.path.join(APPICONSET, filename), 'PNG')
        print(f'wrote AppIcon.appiconset/{filename}')

    contents = {
        'images': [
            {
                **({'appearances': [{'appearance': 'luminosity',
                                     'value': appearance}]} if appearance else {}),
                'filename': filename,
                'idiom': 'universal',
                'platform': 'ios',
                'size': '1024x1024',
            }
            for filename, appearance in variants
        ],
        'info': {'author': 'xcode', 'version': 1},
    }
    with open(os.path.join(APPICONSET, 'Contents.json'), 'w') as f:
        json.dump(contents, f, indent=2)
        f.write('\n')
    print('wrote AppIcon.appiconset/Contents.json')


def generate_web(torch):
    def save(img, filename):
        out = os.path.join(WEB_IMAGES, filename)
        img.save(out, 'PNG', optimize=True)
        print(f'wrote {os.path.relpath(out, ROOT)} ({os.path.getsize(out) // 1024}KB)')

    # iOS turns transparent touch-icon pixels black, so this one is opaque.
    save(render_torch(180, TORCH_FRAC, torch).convert('RGB'), 'apple-touch-icon.png')
    # "any" icons are shown unmasked (desktop installs, older launchers), so
    # they get the legacy mipmaps' rounded square around the Play-icon torch.
    for size in (192, 512):
        save(mask_shape(render_torch(size, TORCH_FRAC, torch), 'square'),
             f'app-icon-{size}.png')
    save(render_torch(512, MASKABLE_TORCH_FRAC, torch).convert('RGB'),
         'app-icon-maskable-512.png')


def main():
    with sync_playwright() as p:
        browser = p.chromium.launch()
        torch = Torch(browser.new_page())
        for name, radius, safe in (
                ('adaptive', torch.radius(ADAPTIVE_TORCH_HEIGHT), ADAPTIVE_SAFE_RADIUS),
                ('maskable', torch.radius(MASKABLE_TORCH_FRAC), MASKABLE_SAFE_RADIUS)):
            if radius > safe:
                raise SystemExit(f'the {name} icon would be cropped: the torch reaches {radius:.2f}, the safe circle ends at {safe}')
        generate_android(torch)
        generate_ios(torch)
        generate_web(torch)
        browser.close()


if __name__ == '__main__':
    main()
