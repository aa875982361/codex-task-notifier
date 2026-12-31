## Dependencies bundled for offline use

- `nacl-fast.min.js` is the unmodified TweetNaCl.js 0.14.5 npm distribution (Unlicense, see LICENSE-tweetnacl).
- `QRCode/` comes from qrcode-terminal 0.12.0, vendor/QRCode. See LICENSE-qrcode-terminal and the original MIT attribution in QRCode/index.js.

Both are used only by the local Node.js helper for encrypted connections. The plugin makes no runtime package downloads.
