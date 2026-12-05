package app.tallybadger.companion.core

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import okhttp3.Response
import java.io.IOException
import java.security.cert.CertificateException

/** Why a call to the Instance did not give an answer the app can use. */
sealed interface ApiError {
    /** The Instance's certificate is not the one paired with: the owner must scan a new QR code. */
    data object CertificateChanged : ApiError

    /** 401: the key was revoked, expired or deleted. */
    data object KeyRevoked : ApiError

    /** 403: the key lacks a Permission the app needs. */
    data object Forbidden : ApiError

    /** The Instance could not be reached (offline, away from home, dropped connection, bad reply). */
    data class Unreachable(val message: String) : ApiError

    /** The Instance understood the request and refused it (4xx other than 401/403). */
    data class Rejected(val status: Int, val detail: String) : ApiError

    /** 5xx. */
    data class ServerError(val status: Int) : ApiError
}

sealed interface ApiResult<out T> {
    data class Success<T>(val value: T) : ApiResult<T>
    data class Failure(val error: ApiError) : ApiResult<Nothing>
}

/** The Instance API as the Companion app uses it, over HTTPS pinned to the paired certificate. */
class InstanceClient(
    private val pairing: Pairing,
    private val http: OkHttpClient = PinnedHttp.client(pairing.sha256),
) {
    private val baseUrl = pairing.url.trimEnd('/')

    /** `/health` needs no key. */
    fun health(): ApiResult<InstanceInfo> = get("/health", authenticated = false) { json ->
        val o = json.jsonObject
        InstanceInfo(
            name = o.text("instance_name") ?: "TallyBadger",
            kind = when (o.text("instance_kind")?.lowercase()) {
                "prod" -> InstanceKind.PROD
                "uat" -> InstanceKind.UAT
                else -> InstanceKind.OTHER
            },
            release = o.text("release") ?: "",
        )
    }

    fun accounts(): ApiResult<List<Account>> = get("/accounts") { json ->
        json.jsonArray.map {
            val o = it.jsonObject
            Account(o.long("id"), o.text("name") ?: "", o.text("type") ?: "", o["is_active"]?.jsonPrimitive?.boolean ?: true)
        }
    }

    fun parties(): ApiResult<List<Party>> = get("/parties") { json ->
        json.jsonArray.map {
            val o = it.jsonObject
            Party(
                o.long("id"), o.text("name") ?: "", o.text("role") ?: "both",
                o["is_active"]?.jsonPrimitive?.boolean ?: true,
                o["default_expense_account_id"]?.takeIf { v -> v !is kotlinx.serialization.json.JsonNull }?.jsonPrimitive?.long,
            )
        }
    }

    /** The largest PDF the Instance accepts, from `GET /ledger-settings` (readable with `accounts:read`). */
    fun uploadLimitBytes(): ApiResult<Long> = get("/ledger-settings") { json ->
        json.jsonObject.long("max_attachment_upload_bytes")
    }

    fun upload(draft: CaptureDraft, pdf: ByteArray): ApiResult<UploadReceipt> {
        val body = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("file", "${draft.clientId}.pdf", pdf.toRequestBody("application/pdf".toMediaType()))
            .addFormDataPart("details", detailsJson(draft).toString())
            .build()
        val request = Request.Builder().url("$baseUrl/captures").post(body).authorized().build()
        return execute(request) { response, json ->
            val o = json.jsonObject
            UploadReceipt(
                clientId = o.text("client_id") ?: draft.clientId,
                status = CaptureStatus.fromWire(o.text("status") ?: throw ProtocolException("no status")),
                reviewReasons = o.reasons(),
                created = response.code == 201,
            )
        }
    }

    /** Statuses of Captures this key's User uploaded, keyed by `client_id`. Unknown ids are simply absent. */
    fun statuses(clientIds: List<String>): ApiResult<Map<String, CaptureStatusEntry>> {
        val found = LinkedHashMap<String, CaptureStatusEntry>()
        for (chunk in clientIds.chunked(STATUS_BATCH)) {
            when (val result = get("/captures/status?client_ids=${chunk.joinToString(",")}") { json ->
                json.jsonArray.map { it.jsonObject }
            }) {
                is ApiResult.Failure -> return result
                is ApiResult.Success -> result.value.forEach { o ->
                    val id = o.text("client_id") ?: return@forEach
                    found[id] = CaptureStatusEntry(
                        CaptureStatus.fromWire(o.text("status") ?: throw ProtocolException("no status")), o.reasons(),
                    )
                }
            }
        }
        return ApiResult.Success(found)
    }

    private fun <T> get(path: String, authenticated: Boolean = true, parse: (JsonElement) -> T): ApiResult<T> {
        val builder = Request.Builder().url(baseUrl + path).get()
        val request = (if (authenticated) builder.authorized() else builder).build()
        return execute(request) { _, json -> parse(json) }
    }

    private fun Request.Builder.authorized() = header("Authorization", "Bearer ${pairing.key}")

    private fun <T> execute(request: Request, parse: (Response, JsonElement) -> T): ApiResult<T> {
        try {
            http.newCall(request).execute().use { response ->
                val text = response.body?.string().orEmpty()
                return when (response.code) {
                    200, 201 -> try {
                        ApiResult.Success(parse(response, Json.parseToJsonElement(text)))
                    } catch (e: Exception) {
                        ApiResult.Failure(ApiError.Unreachable("Unexpected reply from the Instance: ${e.message}"))
                    }
                    401 -> ApiResult.Failure(ApiError.KeyRevoked)
                    403 -> ApiResult.Failure(ApiError.Forbidden)
                    in 400..499 -> ApiResult.Failure(ApiError.Rejected(response.code, detailOf(text)))
                    else -> ApiResult.Failure(ApiError.ServerError(response.code))
                }
            }
        } catch (e: IOException) {
            return ApiResult.Failure(
                if (e.causes().any { it is PinMismatchException }) ApiError.CertificateChanged
                else ApiError.Unreachable(e.message ?: e.javaClass.simpleName),
            )
        }
    }

    private fun Throwable.causes(): Sequence<Throwable> = generateSequence(this) { it.cause?.takeIf { c -> c !== it } }

    private fun detailOf(body: String): String = try {
        val detail = Json.parseToJsonElement(body).jsonObject["detail"]
        if (detail is JsonPrimitive) detail.content else detail?.toString() ?: body
    } catch (e: Exception) {
        body
    }

    private fun JsonObject.text(name: String): String? = this[name]?.let { (it as? JsonPrimitive)?.contentOrNull }

    private fun JsonObject.long(name: String): Long =
        this[name]?.jsonPrimitive?.long ?: throw ProtocolException("missing '$name'")

    private fun JsonObject.reasons(): List<ReviewReason> =
        (this["review_reasons"] as? JsonArray).orEmpty().map {
            ReviewReason(it.jsonObject.text("code") ?: "", it.jsonObject.text("message") ?: "")
        }

    private fun detailsJson(d: CaptureDraft): JsonObject = buildJsonObject {
        put("client_id", d.clientId)
        d.partyId?.let { put("party_id", it) }
        d.partyName?.let { put("party_name", it) }
        put("expense_account_id", d.expenseAccountId)
        put("amount", d.amount.toPlainString())
        put("bill_date", d.billDate.toString())
        d.dueDate?.let { put("due_date", it.toString()) }
        put("summary", d.summary)
        d.externalReference?.let { put("external_reference", it) }
        put("payment_kind", d.paymentKind.wire)
        d.cashAccountId?.let { put("cash_account_id", it) }
        put("captured_at", d.capturedAt.toString())
        d.pageCount?.let { put("page_count", it) }
    }

    private companion object {
        const val STATUS_BATCH = 50
    }
}
