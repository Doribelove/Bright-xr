// Decode the definite-length CBOR maps and JPEG byte strings used by 425 rosbridge.
// Bound allocations and nesting before visiting any packet-controlled length.
module.exports = function decodeCameraCbor(packet) {
    if (!(packet instanceof ArrayBuffer) || !packet.byteLength || packet.byteLength > 2 * 1024 * 1024) {
        throw new Error("Invalid camera CBOR packet size");
    }
    const bytes = Buffer.from(packet);
    let offset = 0;
    let items = 0;
    function take(n) {
        if (n > bytes.length - offset) throw new Error("Truncated camera CBOR");
        const start = offset;
        offset += n;
        return start;
    }
    function length(info) {
        if (info < 24) return info;
        if (info === 24) return bytes.readUInt8(take(1));
        if (info === 25) return bytes.readUInt16BE(take(2));
        if (info === 26) return bytes.readUInt32BE(take(4));
        if (info === 27) {
            const n = bytes.readBigUInt64BE(take(8));
            if (n <= BigInt(Number.MAX_SAFE_INTEGER)) return Number(n);
        }
        throw new Error("Unsupported camera CBOR length");
    }
    function item(depth) {
        if (depth > 12 || ++items > 256) throw new Error("Camera CBOR nesting or item limit");
        const header = bytes.readUInt8(take(1)), major = header >> 5, info = header & 31;
        if (major === 7) {
            if (info === 20) return false;
            if (info === 21) return true;
            if (info === 22 || info === 23) return null;
            if (info === 26) return bytes.readFloatBE(take(4));
            if (info === 27) return bytes.readDoubleBE(take(8));
            throw new Error("Unsupported camera CBOR value");
        }
        const n = length(info);
        if (major === 0) return n;
        if (major === 1) return -1 - n;
        if (major === 2) { const at = take(n); return bytes.subarray(at, at + n); }
        if (major === 3 && n <= 65536) { const at = take(n); return bytes.toString("utf8", at, at + n); }
        if (major === 4 && n <= 64) return Array.from({ length: n }, () => item(depth + 1));
        if (major === 5 && n <= 64) {
            const map = Object.create(null);
            for (let i = 0; i < n; i++) {
                const key = item(depth + 1);
                if (typeof key !== "string" || Object.hasOwn(map, key)) throw new Error("Invalid camera CBOR key");
                map[key] = item(depth + 1);
            }
            return map;
        }
        if (major === 6) return item(depth + 1);
        throw new Error("Unsupported camera CBOR item");
    }
    const value = item(0);
    if (offset !== bytes.length) throw new Error("Trailing camera CBOR data");
    return value;
};
