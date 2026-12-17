package io.maggar.engine

import java.math.BigInteger
import java.security.MessageDigest
import java.security.SecureRandom
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec

/**
 * La clave de administración, igual que adminkey.py del ordenador: de la contraseña se deriva
 * una clave privada (PBKDF2) y de ella una pública (grupo 14 del RFC 3526). La partida solo
 * guarda la pública y la sal; los comandos se firman con Schnorr. Así, cuando los móviles y
 * los ordenadores jueguen juntos (fase 2), las claves y las firmas serán las mismas.
 */
object AdminKey {
    val P = BigInteger(
        "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B22514A08798E3404DD" +
        "EF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED" +
        "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8FD24CF5F" +
        "83655D23DCA3AD961C62F356208552BB9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B" +
        "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA0510" +
        "15728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
    val Q: BigInteger = P.subtract(BigInteger.ONE).shiftRight(1)
    val G: BigInteger = BigInteger.valueOf(4)
    const val KDF_ROUNDS = 300_000
    private val random = SecureRandom()

    fun hex(b: ByteArray) = b.joinToString("") { String.format(java.util.Locale.ROOT, "%02x", it) }
    fun unhex(s: String) = ByteArray(s.length / 2) { s.substring(it * 2, it * 2 + 2).toInt(16).toByte() }

    fun newSalt(): String = ByteArray(16).also { random.nextBytes(it) }.let(::hex)

    /** PBKDF2-HMAC-SHA256 hecho a mano: así no depende de cómo cada Android codifica la clave. */
    fun pbkdf2(password: ByteArray, salt: ByteArray, rounds: Int, dkLen: Int): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        require(password.isNotEmpty()) { "empty password" }
        mac.init(SecretKeySpec(password, "HmacSHA256"))
        val out = ByteArray(dkLen)
        var block = 1
        var pos = 0
        while (pos < dkLen) {
            mac.update(salt)
            mac.update(byteArrayOf((block ushr 24).toByte(), (block ushr 16).toByte(), (block ushr 8).toByte(), block.toByte()))
            var u = mac.doFinal()
            val t = u.copyOf()
            for (i in 1 until rounds) {
                u = mac.doFinal(u)
                for (j in t.indices) t[j] = (t[j].toInt() xor u[j].toInt()).toByte()
            }
            val n = minOf(t.size, dkLen - pos)
            System.arraycopy(t, 0, out, pos, n)
            pos += n
            block++
        }
        return out
    }

    fun privateKey(password: String, saltHex: String): BigInteger {
        val raw = pbkdf2(password.toByteArray(Charsets.UTF_8), unhex(saltHex), KDF_ROUNDS, 64)
        return BigInteger(1, raw).mod(Q.subtract(BigInteger.ONE)).add(BigInteger.ONE)
    }

    fun publicKey(x: BigInteger): String = G.modPow(x, P).toString(16)

    private fun challengeHash(r: BigInteger, message: String): BigInteger {
        val rb = r.toByteArray().let { b -> ByteArray(256).also { out ->
            val src = if (b.size > 256) b.copyOfRange(b.size - 256, b.size) else b
            System.arraycopy(src, 0, out, 256 - src.size, src.size) } }
        val md = MessageDigest.getInstance("SHA-256")
        md.update(rb)
        md.update(message.toByteArray(Charsets.UTF_8))
        return BigInteger(1, md.digest()).mod(Q)
    }

    private fun randomBelowQ(): BigInteger {
        while (true) {
            val k = BigInteger(Q.bitLength(), random)
            if (k.signum() > 0 && k < Q) return k
        }
    }

    fun sign(x: BigInteger, message: String): Pair<String, String> {
        val k = randomBelowQ()
        val r = G.modPow(k, P)
        val e = challengeHash(r, message)
        val s = k.add(e.multiply(x)).mod(Q)
        return Pair(e.toString(16), s.toString(16))
    }

    fun verify(publicHex: String, message: String, eHex: String, sHex: String): Boolean {
        val y: BigInteger; val e: BigInteger; val s: BigInteger
        try { y = BigInteger(publicHex, 16); e = BigInteger(eHex, 16); s = BigInteger(sHex, 16) } catch (_: Exception) { return false }
        if (!(y > BigInteger.ONE && y < P.subtract(BigInteger.ONE) && y.modPow(Q, P) == BigInteger.ONE &&
              e.signum() >= 0 && e < Q && s.signum() >= 0 && s < Q)) return false
        val r = G.modPow(s, P).multiply(y.modPow(Q.subtract(e), P)).mod(P)
        return MessageDigest.isEqual(challengeHash(r, message).toString(16).toByteArray(), e.toString(16).toByteArray())
    }

    fun adminMessage(gid: String, nonce: String, line: String) = "maggar-admin|$gid|$nonce|$line"

    // ───── Clave para entrar en la partida (como join_key / join_proof de adminkey.py) ─────
    // El anfitrión manda un reto y quien entra responde con un HMAC: la clave no viaja.
    const val JOIN_ROUNDS = 50_000

    fun joinKey(password: String, saltHex: String): String =
        hex(pbkdf2(password.toByteArray(Charsets.UTF_8), unhex(saltHex), JOIN_ROUNDS, 32))

    fun joinProof(keyHex: String, nonce: String): String {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(unhex(keyHex), "HmacSHA256"))
        return hex(mac.doFinal(nonce.toByteArray(Charsets.US_ASCII)))
    }

    fun sameText(a: String, b: String) = MessageDigest.isEqual(a.toByteArray(), b.toByteArray())
}
