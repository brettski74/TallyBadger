package app.tallybadger.companion.logic

import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.ApiResult
import app.tallybadger.companion.core.InstanceInfo
import app.tallybadger.companion.core.Pairing

/** A completed pairing: the secret and pin, and what the Instance said it is. */
data class Paired(val pairing: Pairing, val info: InstanceInfo)

/** Where the pairing lives on the phone; the shell keeps the key secret in the Android Keystore. */
interface PairingStorage {
    fun load(): Paired?
    fun save(paired: Paired)
    fun clear()
}

sealed interface PairOutcome {
    data class Paired(val info: InstanceInfo) : PairOutcome
    data class Failed(val message: String) : PairOutcome
}

/**
 * Pairs the phone from a scanned code. The Instance must answer `/health` over the pinned certificate first, so
 * the owner sees its name and Prod/UAT kind and a wrong code is caught while the QR is still on screen.
 */
class PairingService(
    private val storage: PairingStorage,
    private val health: (Pairing) -> ApiResult<InstanceInfo>,
    private val onUnpaired: () -> Unit,
) {
    fun pair(qrText: String): PairOutcome {
        val pairing = when (val content = QrContent.classify(qrText)) {
            is QrContent.PairingCode -> content.pairing
            is QrContent.DownloadLink ->
                return PairOutcome.Failed("That is the app download code. Scan the pairing code from the API key dialog.")
            is QrContent.Unknown -> return PairOutcome.Failed(content.reason)
        }
        return when (val result = health(pairing)) {
            is ApiResult.Success -> {
                storage.save(Paired(pairing, result.value))
                PairOutcome.Paired(result.value)
            }
            is ApiResult.Failure -> PairOutcome.Failed(
                when (val e = result.error) {
                    ApiError.CertificateChanged ->
                        "The Instance's certificate doesn't match the pairing code. Create a new key and scan its code."
                    is ApiError.Unreachable ->
                        "Could not reach the Instance. Pair while on your home network (${e.message})."
                    else -> FailureText.of(e)
                },
            )
        }
    }

    /** Deletes the key secret and the cached accounts and parties. Captures waiting on the phone are kept. */
    fun unpair() {
        storage.clear()
        onUnpaired()
    }
}
