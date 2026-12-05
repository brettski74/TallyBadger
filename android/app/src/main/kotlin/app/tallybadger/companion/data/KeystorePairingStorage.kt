package app.tallybadger.companion.data

import android.content.Context
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import app.tallybadger.companion.core.InstanceInfo
import app.tallybadger.companion.core.InstanceKind
import app.tallybadger.companion.core.Pairing
import app.tallybadger.companion.logic.Paired
import app.tallybadger.companion.logic.PairingStorage
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * Keeps the API key secret encrypted with an AES key that lives in the Android Keystore, so the secret in app
 * storage is useless without this phone's hardware-backed key. The rest of the pairing is not secret.
 */
class KeystorePairingStorage(context: Context) : PairingStorage {
    private val prefs = context.getSharedPreferences("pairing", Context.MODE_PRIVATE)

    override fun load(): Paired? {
        val url = prefs.getString(URL, null) ?: return null
        val sha = prefs.getString(SHA, null) ?: return null
        val key = try {
            decrypt(prefs.getString(KEY_IV, null) ?: return null, prefs.getString(KEY_CIPHER, null) ?: return null)
        } catch (_: Exception) {
            return null // the Keystore key is gone (restored phone, new lock screen): pair again
        }
        val kind = runCatching { InstanceKind.valueOf(prefs.getString(KIND, "OTHER")!!) }.getOrDefault(InstanceKind.OTHER)
        return Paired(
            Pairing(prefs.getInt(VERSION, Pairing.SUPPORTED_VERSION), url, key, sha),
            InstanceInfo(prefs.getString(NAME, "TallyBadger")!!, kind, prefs.getString(RELEASE, "")!!),
        )
    }

    override fun save(paired: Paired) {
        val (iv, cipherText) = encrypt(paired.pairing.key)
        prefs.edit()
            .putInt(VERSION, paired.pairing.version).putString(URL, paired.pairing.url).putString(SHA, paired.pairing.sha256)
            .putString(KEY_IV, iv).putString(KEY_CIPHER, cipherText)
            .putString(NAME, paired.info.name).putString(KIND, paired.info.kind.name)
            .putString(RELEASE, paired.info.release)
            .apply()
    }

    override fun clear() {
        prefs.edit().clear().apply()
        KeyStore.getInstance(PROVIDER).apply { load(null) }.deleteEntry(ALIAS)
    }

    private fun secretKey(): SecretKey {
        val store = KeyStore.getInstance(PROVIDER).apply { load(null) }
        (store.getKey(ALIAS, null) as? SecretKey)?.let { return it }
        val generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, PROVIDER)
        generator.init(
            KeyGenParameterSpec.Builder(ALIAS, KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setKeySize(256)
                .build(),
        )
        return generator.generateKey()
    }

    private fun encrypt(plain: String): Pair<String, String> {
        val cipher = Cipher.getInstance(TRANSFORMATION).apply { init(Cipher.ENCRYPT_MODE, secretKey()) }
        val cipherText = cipher.doFinal(plain.toByteArray(Charsets.UTF_8))
        return Base64.encodeToString(cipher.iv, Base64.NO_WRAP) to Base64.encodeToString(cipherText, Base64.NO_WRAP)
    }

    private fun decrypt(iv: String, cipherText: String): String {
        val cipher = Cipher.getInstance(TRANSFORMATION).apply {
            init(Cipher.DECRYPT_MODE, secretKey(), GCMParameterSpec(128, Base64.decode(iv, Base64.NO_WRAP)))
        }
        return String(cipher.doFinal(Base64.decode(cipherText, Base64.NO_WRAP)), Charsets.UTF_8)
    }

    private companion object {
        const val PROVIDER = "AndroidKeyStore"
        const val ALIAS = "tallybadger-pairing-key"
        const val TRANSFORMATION = "AES/GCM/NoPadding"
        const val VERSION = "v"
        const val URL = "url"
        const val SHA = "sha256"
        const val KEY_IV = "key_iv"
        const val KEY_CIPHER = "key_cipher"
        const val NAME = "instance_name"
        const val KIND = "instance_kind"
        const val RELEASE = "instance_release"
    }
}
