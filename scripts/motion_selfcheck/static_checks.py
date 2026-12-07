"""Read-only maker checks before compilation or browser startup."""
IMAGE_EXTENSIONS = {'.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg', '.avif', '.bmp', '.tif', '.tiff', '.ico'}
VIEWER_FIELDS = ('name', 'summary', 'explanation', 'note')
BUILD_TERMS = ('标签引线', '引线避让', '身份锚点', '视觉规范', '施工单', '归一化', '坐标系', '占比不超过')
SINGLE_BYTES = 250_000
TOTAL_BYTES = 600_000


def inspect(maker, steps):
    files, findings = [], []
    assets = maker / 'assets'
    if assets.is_symlink():
        raise ValueError('assets 不能是软链接')
    for path in sorted(assets.rglob('*')):
        if path.is_symlink():
            raise ValueError('素材不能是软链接')
        if path.is_file() and path.suffix.lower() in IMAGE_EXTENSIONS:
            record = {'path': path.relative_to(maker).as_posix(), 'bytes': path.stat().st_size}
            files.append(record)
            if record['bytes'] > SINGLE_BYTES:
                findings.append({'code': 'image-size', **record, 'limitBytes': SINGLE_BYTES})
    total = sum(f['bytes'] for f in files)
    if total > TOTAL_BYTES:
        findings.append({'code': 'image-total', 'bytes': total, 'limitBytes': TOTAL_BYTES})
    for number, step in enumerate(steps, 1):
        for field in VIEWER_FIELDS:
            value = step.get(field)
            if isinstance(value, str):
                matches = [term for term in BUILD_TERMS if term in value]
                if matches:
                    findings.append({'code': 'viewer-copy', 'step': number, 'field': field,
                                     'terms': matches, 'text': value})
    return {'imageFiles': files, 'totalImageBytes': total,
            'findings': [dict(severity='FAIL', **issue) for issue in findings]}
