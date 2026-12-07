"""Process the actual held frames captured by the browser, including the text-free backdrop."""
from io import BytesIO
from math import ceil, sqrt

MODES = ('desktop-light', 'desktop-dark', 'plugin-dark')


def luminance(rgb):
    linear = [(v / 255 / 12.92 if v / 255 <= .04045 else ((v / 255 + .055) / 1.055) ** 2.4) for v in rgb]
    return sum(a * b for a, b in zip(linear, (.2126, .7152, .0722)))


def contrast(rgb, alpha, bg):
    foreground = [v * alpha + b * (1 - alpha) for v, b in zip(rgb, bg)]
    a, b = sorted((luminance(foreground), luminance(bg)))
    return (b + .05) / (a + .05)


def painted_glyph(box, scale, original, backdrop):
    # For gradient/pattern ink use the strongest painted pixel in each character.
    # Edge antialiasing lowers contrast; include only differences inside this glyph.
    sx, sy = scale
    left, top = max(0, int(box['x']*sx)), max(0, int(box['y']*sy))
    right = min(original.width, ceil((box['x']+box['width'])*sx))
    bottom = min(original.height, ceil((box['y']+box['height'])*sy))
    if left >= right or top >= bottom:
        return None
    normal, base = original.load(), backdrop.load()
    best = (1., base[left,top], [left/sx,top/sy], normal[left,top])
    for y in range(top,bottom):
        for x in range(left,right):
            ink, bg = normal[x,y], base[x,y]
            if ink != bg:
                ratio = contrast(ink, 1, bg)
                if ratio > best[0]:
                    best = (ratio, bg, [x/sx,y/sy], ink)
    return best


def check_colors(image, viewport, runs, original=None):
    # Sample the actual backdrop behind each character, including images and translucent plates.
    findings = []
    sx, sy = image.width / viewport[0], image.height / viewport[1]
    pixels = image.load()
    for run in runs:
        rgb, alpha = run['rgb'], run['alpha']
        readings = []
        for x, y in run['points']:
            cx, cy = int(x * sx), int(y * sy)
            if rgb is None or not (0 <= cx < image.width and 0 <= cy < image.height):
                continue
            # A 3x3 median suppresses single-pixel edges. The least readable character sets the result.
            backgrounds = [pixels[i, j] for i in range(max(0,cx-1), min(image.width,cx+2))
                           for j in range(max(0,cy-1), min(image.height,cy+2))]
            bg = sorted(backgrounds, key=lambda color: contrast(rgb, alpha, color))[len(backgrounds)//2]
            readings.append((contrast(rgb, alpha, bg), bg, [x, y], rgb))
        if rgb is None:
            readings = [reading for box in run['glyphBoxes']
                        if (reading := painted_glyph(box, (sx,sy), original, image)) is not None]
        if not readings:
            findings.append({'severity':'WARN', 'code':'contrast-unmeasured', 'text':run['text']})
            continue
        ratio, bg, point, foreground = min(readings)
        if ratio < 4.5:
            findings.append({'severity':'FAIL' if ratio < 3.5 else 'WARN', 'code':'contrast',
                             'text':run['text'], 'ratio':round(ratio, 4), 'foreground':foreground,
                             'background':bg, 'opacity':alpha, 'point':point})
    return findings


def srgb_image(image):
    # Ego screenshots may carry the display ICC profile. CSS colors and WCAG use sRGB.
    from PIL import ImageCms
    profile = image.info.get('icc_profile')
    rgb = image.convert('RGB')
    if not profile:
        return rgb
    return ImageCms.profileToProfile(rgb, ImageCms.ImageCmsProfile(BytesIO(profile)), ImageCms.createProfile('sRGB'))


def finish_rows(rows, frames):
    from PIL import Image
    findings = []
    for row in rows:
        runs = row.pop('colors')
        if runs:
            path = frames / f"{row['view']}-{row['step']}-background.png"
            original = None
            if any(run['rgb'] is None for run in runs):
                with Image.open(frames / f"{row['view']}-{row['step']}.png") as shot:
                    original = srgb_image(shot)
            with Image.open(path) as image:
                row['findings'].extend(check_colors(srgb_image(image), row['viewport'], runs, original))
        for issue in row['findings']:
            issue.update(mode=row['view'], step=row['step'])
            findings.append(issue)
    return findings


def make_grid(frames, mode, count, target):
    from PIL import Image, ImageDraw
    columns = min(4, ceil(sqrt(count)))
    with Image.open(frames / f'{mode}-1.png') as first:
        width = min(420, first.width)
        height = round(first.height * width / first.width)
    grid = Image.new('RGB', (columns * width, ceil(count / columns) * (height + 24)), '#eeeeee')
    pen = ImageDraw.Draw(grid)
    for step in range(1, count + 1):
        with Image.open(frames / f'{mode}-{step}.png') as source:
            tile = srgb_image(source).resize((width, height), Image.Resampling.LANCZOS)
        x, y = ((step-1) % columns) * width, ((step-1) // columns) * (height+24)
        pen.text((x+7, y+4), f'Step {step}', fill='#151515')
        grid.paste(tile, (x, y+24))
    grid.save(target)
