// Local only. Receive sensitive inputs via stdin, never through process arguments.
const nacl = require('./vendor/nacl-fast.min.js')
const { randomBytes } = require('node:crypto')
const b64 = bytes => Buffer.from(bytes).toString('base64url')
const input = JSON.parse(require('node:fs').readFileSync(0, 'utf8'))
function run() {
  if (input.action === 'keys') {
    const sender = nacl.box.keyPair.fromSecretKey(randomBytes(32))
    const receiver = nacl.box.keyPair.fromSecretKey(randomBytes(32))
    return { keys: { desktop: b64(sender.publicKey), privateKey: b64(sender.secretKey), phone: b64(receiver.publicKey) },
      receiver: b64(receiver.secretKey) }
  }
  if (input.action === 'transfer') {
    const qr = new (require('./vendor/QRCode'))(-1, 0)
    const ephemeral = nacl.box.keyPair.fromSecretKey(randomBytes(32))
    const desktop = b64(ephemeral.publicKey)
    const secret = b64(randomBytes(32))
    qr.addData(['codex-project', '4', input.code, secret, desktop, input.scope, input.mode, input.purpose].join(':'))
    qr.make()
    return { desktop, secret, privateKey: b64(ephemeral.secretKey), modules: qr.modules }
  }
  if (input.action === 'export') {
    const { keys, receiver } = input.binding
    if (receiver) {
      if (b64(nacl.box.keyPair.fromSecretKey(Buffer.from(receiver, 'base64url')).publicKey) !== keys.phone)
        throw Error('invalid recipient key')
      return { privateKey: receiver, desktop: keys.desktop }
    }
    // Legacy V3: export the binding-specific NaCl precomputed key only.
    // Never send the computer's private key or the local routing index key.
    const shared = nacl.box.before(Buffer.from(keys.phone, 'base64url'), Buffer.from(keys.privateKey, 'base64url'))
    return { sharedKey: b64(shared) }
  }
  if (input.action === 'pair') {
    const QR = require('./vendor/QRCode')
    const keys = nacl.box.keyPair.fromSecretKey(randomBytes(32))
    const secret = b64(randomBytes(32))
    const desktop = b64(keys.publicKey)
    const qr = new QR(-1, 0)
    const data = ['codex-project', '3', input.code, secret, desktop, input.scope, input.mode].join(':')
    qr.addData(data)
    qr.make()
    return { desktop, secret, privateKey: b64(keys.secretKey), modules: qr.modules }
  }
  if (input.action !== 'seal') throw Error('unknown action')
  const privateKey = Buffer.from(input.privateKey, 'base64url')
  const phone = Buffer.from(input.phone, 'base64url')
  if (b64(nacl.box.keyPair.fromSecretKey(privateKey).publicKey) !== input.desktop ||
      !nacl.scalarMult(privateKey, phone).some(Boolean)) throw Error('invalid key')
  const nonce = randomBytes(24)
  const ciphertext = nacl.box(Buffer.from(JSON.stringify(input.message)), nonce, phone, privateKey)
  return { version: 1, key_id: input.phone, nonce: b64(nonce), ciphertext: b64(ciphertext) }
}
process.stdout.write(JSON.stringify(run()))
