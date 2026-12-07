"""Small synthetic presentation for delivery protocol tests."""


def presentation(binding):
    return {
        "schema": "motion-presentation/v1",
        "binding": binding,
        "title": "隔离动画",
        "capabilities": {"inspect": False, "theme": False, "accent": False},
        "steps": [{
            "id": "first", "title": "第一步", "text": "测试因果关系",
            "sourceQuote": "", "fieldPaths": ["structure.components[0]"],
            "start": 0, "boundaryEnd": 3, "motionEnd": 2, "timeSource": "authored",
        }],
    }
