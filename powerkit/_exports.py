"""子包的公开导出按需解析，帮助和无关命令不导入数据分析及报表依赖。"""

from importlib import import_module


def lazy_exports(namespace, exports):
    def resolve(name):
        if name not in exports:
            raise AttributeError(f"module {namespace['__name__']!r} has no attribute {name!r}")
        module, attr = exports[name]
        value = getattr(import_module(module, namespace["__name__"]), attr)
        namespace[name] = value
        return value

    def names():
        return sorted(namespace.keys() | exports.keys())

    return list(exports), resolve, names
