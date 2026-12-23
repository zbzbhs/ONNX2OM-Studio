"""不依赖 onnx 库，手工拼一个最小 ONNX 文件用于自测解析器。"""
import struct
import sys
from pathlib import Path


def varint(n: int) -> bytes:
    n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def fv(no: int, v: int) -> bytes:  # varint field
    return varint((no << 3) | 0) + varint(v)


def fb(no: int, b: bytes) -> bytes:  # length-delimited field
    return varint((no << 3) | 2) + varint(len(b)) + b


def fs(no: int, s: str) -> bytes:
    return fb(no, s.encode("utf-8"))


def value_info(name, elem, dims):
    shape = b"".join(fb(1, fv(1, d) if isinstance(d, int) else fs(2, d)) for d in dims)
    tensor_type = fv(1, elem) + fb(2, shape)
    return fs(1, name) + fb(2, fb(1, tensor_type))


def node(op, ins, outs, name=""):
    out = b"".join(fs(1, i) for i in ins) + b"".join(fs(2, o) for o in outs)
    if name:
        out += fs(3, name)
    return out + fs(4, op)


def initializer(name, dims, dtype=1):
    out = b"".join(fv(1, d) for d in dims) + fv(2, dtype) + fs(8, name)
    return out + fb(9, struct.pack("<%df" % (dims[0] * dims[1]), *([0.5] * (dims[0] * dims[1]))))


def build_model(opset=17, metadata=None):
    nodes = b"".join([
        fb(1, node("Conv", ["images", "w"], ["c1"], "conv_0")),
        fb(1, node("Relu", ["c1"], ["r1"], "relu_0")),
        fb(1, node("Conv", ["r1", "w"], ["c2"], "conv_1")),
        fb(1, node("Sigmoid", ["c2"], ["output0"], "sig_0")),
    ])
    graph = (
        nodes
        + fs(2, "test_graph")
        + fb(5, initializer("w", [8, 3, 3, 3]))
        # 旧 IR 习惯：initializer 同时出现在 input 里，解析器应剔除
        + fb(11, value_info("images", 1, [1, 3, 640, 640]))
        + fb(11, value_info("w", 1, [8, 3, 3, 3]))
        + fb(12, value_info("output0", 1, [1, 84, 8400]))
        + fb(13, value_info("c1", 1, ["batch", 8, 320, 320]))
    )
    meta_b = b"".join(fb(14, fs(1, str(k)) + fs(2, str(v))) for k, v in (metadata or {}).items())
    model = (
        fv(1, 8)  # ir_version
        + fs(2, "pytorch")  # producer_name
        + fs(3, "2.5.0")  # producer_version
        + fb(7, graph)  # graph
        + fb(8, fs(1, "") + fv(2, opset))  # opset_import
        + meta_b  # metadata_props（YOLOv8 的 names 就在这里）
    )
    return model


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "test_model.onnx")
    names = sys.argv[2] if len(sys.argv) > 2 else None
    out.write_bytes(build_model(metadata={"names": names} if names else None))
    print("wrote", out, out.stat().st_size, "bytes")
