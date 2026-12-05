package app.tallybadger.companion.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

class InvalidPairingException(message: String) : IllegalArgumentException(message)

/** What the pairing QR code carries: the Instance, the API key secret and the public key to pin (the SHA-256 of the leaf's SubjectPublicKeyInfo). */
data class Pairing(val version: Int, val url: String, val key: String, val sha256: String) {
    /** Leaves the API key out, so a log line or crash report can't leak it. */
    override fun toString() = "Pairing(version=$version, url=$url, key=<hidden>, sha256=$sha256)"

    companion object {
        const val SUPPORTED_VERSION = 2

        /** Parses the QR payload `{v, url, key, sha256}`. Only `v: 2` is accepted. The hash is normalised to lowercase hex. */
        fun parse(payload: String): Pairing {
            val obj: JsonObject = try {
                Json.parseToJsonElement(payload).jsonObject
            } catch (e: Exception) {
                throw InvalidPairingException("This is not a TallyBadger pairing code")
            }
            fun text(name: String) = obj[name]?.jsonPrimitive?.contentOrNull?.takeIf { it.isNotBlank() }
                ?: throw InvalidPairingException("The pairing code has no '$name'")
            val version = obj["v"]?.jsonPrimitive?.intOrNull
                ?: throw InvalidPairingException("The pairing code has no version")
            if (version != SUPPORTED_VERSION) {
                throw InvalidPairingException("Pairing code version $version is not supported by this app; update the app or the Instance and scan a new code")
            }
            val url = text("url").trimEnd('/')
            if (!url.startsWith("https://")) throw InvalidPairingException("The Instance URL must be https")
            val sha = text("sha256").filter { it != ':' && !it.isWhitespace() }.lowercase()
            if (sha.length != 64 || !sha.all { it in '0'..'9' || it in 'a'..'f' }) {
                throw InvalidPairingException("The pairing code's public key hash is malformed")
            }
            return Pairing(version, url, text("key"), sha)
        }
    }
}
