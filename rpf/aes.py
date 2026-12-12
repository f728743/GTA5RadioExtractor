"""Small AES ECB adapter for macOS CommonCrypto or PyCryptodome on Windows."""

try:
    from Crypto.Cipher import AES
except ImportError:
    import ctypes
    import sys

    if sys.platform != "darwin":
        raise RuntimeError("Install pycryptodome: python -m pip install pycryptodome")

    class AES:
        MODE_ECB = 2

        @classmethod
        def new(cls, key, mode):
            instance = cls()
            instance.key = key
            return instance

        def decrypt(self, data):
            lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
            size = ctypes.c_size_t
            fn = lib.CCCrypt
            fn.argtypes = [ctypes.c_uint32] * 3 + [
                ctypes.c_void_p,
                size,
                ctypes.c_void_p,
                ctypes.c_void_p,
                size,
                ctypes.c_void_p,
                size,
                ctypes.POINTER(size),
            ]
            output = ctypes.create_string_buffer(len(data))
            written = size()
            if fn(
                1,
                0,
                2,
                self.key,
                len(self.key),
                None,
                data,
                len(data),
                output,
                len(data),
                ctypes.byref(written),
            ):
                raise ValueError("AES ECB decryption failed")
            return output.raw[: written.value]
