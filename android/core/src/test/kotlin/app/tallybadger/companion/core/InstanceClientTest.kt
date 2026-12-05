package app.tallybadger.companion.core

import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import okhttp3.tls.HandshakeCertificates
import okhttp3.tls.HeldCertificate
import java.math.BigDecimal
import java.time.Instant
import java.time.LocalDate
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlin.test.assertNull
import kotlin.test.assertTrue

class InstanceClientTest {
    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private val draft = CaptureDraft(
        clientId = "5b2f0b5e-4c52-4b1e-9d57-0e3f6a1c0a11",
        partyId = 7,
        partyName = null,
        expenseAccountId = 12,
        amount = BigDecimal("123.40"),
        billDate = LocalDate.of(2026, 11, 30),
        dueDate = LocalDate.of(2026, 12, 14),
        summary = "Roof repair",
        externalReference = "INV-9",
        paymentKind = PaymentKind.CASH,
        cashAccountId = 3,
        capturedAt = Instant.parse("2026-11-30T03:04:05Z"),
        pageCount = 2,
    )

    // --- pairing payload -------------------------------------------------------------------

    @Test
    fun `parses the pairing QR payload`() {
        val hex = "ab".repeat(32)
        val colons = hex.uppercase().chunked(2).joinToString(":")
        val pairing = Pairing.parse("""{"v":2,"url":"https://tally.lan:8443/","key":"tbk_a.b","sha256":"$colons"}""")
        assertEquals("https://tally.lan:8443", pairing.url)
        assertEquals("tbk_a.b", pairing.key)
        assertEquals(hex, pairing.sha256)
    }

    @Test
    fun `rejects pairing payloads that are not ours`() {
        val hex = "ab".repeat(32)
        for (bad in listOf("not json", """{"v":1,"url":"https://x","key":"k","sha256":"$hex"}""",
            """{"v":3,"url":"https://x","key":"k","sha256":"$hex"}""",
            """{"v":2,"url":"http://x","key":"k","sha256":"$hex"}""", """{"v":2,"url":"https://x","key":"k"}""",
            """{"v":2,"url":"https://x","key":"k","sha256":"abcd"}""")) {
            assertTrue(runCatching { Pairing.parse(bad) }.exceptionOrNull() is InvalidPairingException, bad)
        }
    }

    // --- certificate pinning ---------------------------------------------------------------

    @Test
    fun `accepts a self-signed certificate that matches the pinned public key`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"status":"ok","instance_name":"Home","instance_kind":"prod","release":"r1"}"""))
            val result = InstanceClient(instance.pairing()).health()
            val info = (result as ApiResult.Success).value
            assertEquals(InstanceInfo(name = "Home", kind = InstanceKind.PROD, release = "r1"), info)
        }
    }

    @Test
    fun `rejects a certificate whose key does not match the pinned public key`() {
        TestInstance().use { instance ->
            val otherPublicKeyHash = TestInstance.publicKeyHashOf(TestInstance.selfSigned())
            val result = InstanceClient(instance.pairing(pinned = otherPublicKeyHash)).health()
            assertEquals(ApiResult.Failure(ApiError.CertificateChanged), result)
            assertEquals(0, instance.server.requestCount)
        }
    }

    @Test
    fun `a pairing code with an unsupported version says so`() {
        val hex = "ab".repeat(32)
        val e = runCatching { Pairing.parse("""{"v":1,"url":"https://x","key":"k","sha256":"$hex"}""") }.exceptionOrNull()
        assertTrue(e is InvalidPairingException && e.message!!.contains("version 1"), e.toString())
    }

    @Test
    fun `a renewed certificate with the same key is accepted`() {
        val original = TestInstance.selfSigned()
        val renewed = HeldCertificate.Builder().keyPair(original.keyPair).commonName("renewed.lan").build()
        assertTrue(original.certificate.encoded.toList() != renewed.certificate.encoded.toList())
        TestInstance(renewed).use { instance ->
            instance.server.enqueue(json("""{"status":"ok","instance_name":"Home","instance_kind":"prod","release":"r1"}"""))
            val result = InstanceClient(instance.pairing(pinned = TestInstance.publicKeyHashOf(original))).health()
            assertIs<ApiResult.Success<InstanceInfo>>(result)
        }
    }

    @Test
    fun `a certificate with a different key is reported as certificate changed`() {
        TestInstance().use { instance ->
            val result = InstanceClient(instance.pairing(pinned = TestInstance.publicKeyHashOf(TestInstance.selfSigned()))).health()
            assertEquals(ApiResult.Failure(ApiError.CertificateChanged), result)
        }
    }

    @Test
    fun `a CA-signed certificate is trusted only when its leaf is the pinned one`() {
        val root = HeldCertificate.Builder().certificateAuthority(0).commonName("Some CA").build()
        val leaf = HeldCertificate.Builder().commonName("tallybadger.lan").signedBy(root).build()
        val certs = HandshakeCertificates.Builder().heldCertificate(leaf, root.certificate).build()
        val server = okhttp3.mockwebserver.MockWebServer()
        server.useHttps(certs.sslSocketFactory(), false)
        server.start()
        try {
            server.enqueue(json("""{"status":"ok","instance_name":"Home","instance_kind":"uat","release":"r1"}"""))
            val url = server.url("/").toString().trimEnd('/')
            val wrongPin = TestInstance.publicKeyHashOf(root) // valid CA, but not the leaf key
            val rejected = InstanceClient(Pairing(2, url, "k", wrongPin)).health()
            assertEquals(ApiResult.Failure(ApiError.CertificateChanged), rejected)
            val accepted = InstanceClient(Pairing(2, url, "k", TestInstance.publicKeyHashOf(leaf))).health()
            assertIs<ApiResult.Success<InstanceInfo>>(accepted)
            assertEquals(InstanceKind.UAT, accepted.value.kind)
        } finally {
            server.shutdown()
        }
    }

    // --- outcomes --------------------------------------------------------------------------

    @Test
    fun `reports a revoked key`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"detail":"Invalid API key"}""", 401))
            val result = InstanceClient(instance.pairing()).accounts()
            assertEquals(ApiResult.Failure(ApiError.KeyRevoked), result)
        }
    }

    @Test
    fun `reports a key that lacks a permission`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"detail":"Missing permission"}""", 403))
            assertEquals(ApiResult.Failure(ApiError.Forbidden), InstanceClient(instance.pairing()).parties())
        }
    }

    @Test
    fun `reports an unreachable instance when the connection drops`() {
        TestInstance().use { instance ->
            instance.server.enqueue(MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST))
            val result = InstanceClient(instance.pairing()).accounts()
            assertIs<ApiResult.Failure>(result)
            assertIs<ApiError.Unreachable>(result.error)
        }
    }

    // --- wire format -----------------------------------------------------------------------

    @Test
    fun `sends the key as a Bearer token and reads accounts parties and the upload limit`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""[{"id":12,"name":"Repairs","type":"expense","is_active":true,"created_at":"x"},
                {"id":3,"name":"Petty cash","type":"asset","is_active":false}]"""))
            instance.server.enqueue(json("""[{"id":7,"name":"Acme Roofing","role":"vendor","is_active":true,
                "default_expense_account_id":12,"match_patterns":[]}]"""))
            instance.server.enqueue(json("""{"max_attachment_upload_bytes":5242880,"max_scanned_pages":10}"""))
            val client = InstanceClient(instance.pairing(key = "tbk_x.y"))

            val accounts = (client.accounts() as ApiResult.Success).value
            val parties = (client.parties() as ApiResult.Success).value
            val limit = (client.uploadLimitBytes() as ApiResult.Success).value

            assertEquals(listOf(Account(12, "Repairs", "expense", true), Account(3, "Petty cash", "asset", false)), accounts)
            assertEquals(listOf(Party(7, "Acme Roofing", "vendor", true, 12)), parties)
            assertEquals(5242880L, limit)
            val paths = (1..3).map { instance.server.takeRequest() }
            assertEquals(listOf("/accounts", "/parties", "/ledger-settings"), paths.map { it.path })
            assertTrue(paths.all { it.getHeader("Authorization") == "Bearer tbk_x.y" })
        }
    }

    @Test
    fun `uploads a capture as multipart with the PDF and the JSON details`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"client_id":"${draft.clientId}","status":"pending_review",
                "review_reasons":[{"code":"unknown_party","message":"Party unknown"}]}""", 201))
            val result = InstanceClient(instance.pairing()).upload(draft, "%PDF-1.4 fake".toByteArray())

            val receipt = (result as ApiResult.Success).value
            assertEquals(CaptureStatus.PENDING_REVIEW, receipt.status)
            assertEquals(listOf(ReviewReason("unknown_party", "Party unknown")), receipt.reviewReasons)

            val request = instance.server.takeRequest()
            assertEquals("POST", request.method)
            assertEquals("/captures", request.path)
            assertTrue(request.getHeader("Content-Type")!!.startsWith("multipart/form-data"))
            val body = request.body.readUtf8()
            assertTrue("""name="file"""" in body && "Content-Type: application/pdf" in body && "%PDF-1.4 fake" in body)
            assertTrue("""name="details"""" in body)
            for (fragment in listOf(
                "\"client_id\":\"${draft.clientId}\"", "\"party_id\":7", "\"expense_account_id\":12",
                "\"amount\":\"123.40\"", "\"bill_date\":\"2026-11-30\"", "\"due_date\":\"2026-12-14\"",
                "\"summary\":\"Roof repair\"", "\"external_reference\":\"INV-9\"", "\"payment_kind\":\"cash\"",
                "\"cash_account_id\":3", "\"captured_at\":\"2026-11-30T03:04:05Z\"", "\"page_count\":2",
            )) {
                assertTrue(fragment in body, "details should contain $fragment but was: $body")
            }
        }
    }

    @Test
    fun `a repeated upload answered 200 is reported as already known`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"client_id":"${draft.clientId}","status":"posted","review_reasons":[]}""", 200))
            val receipt = (InstanceClient(instance.pairing()).upload(draft, "%PDF-".toByteArray()) as ApiResult.Success).value
            assertEquals(CaptureStatus.POSTED, receipt.status)
            assertEquals(false, receipt.created)
        }
    }

    @Test
    fun `reports a rejected upload with the server's reason`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"detail":"capture document must be a PDF"}""", 415))
            val result = InstanceClient(instance.pairing()).upload(draft, "x".toByteArray())
            assertEquals(ApiResult.Failure(ApiError.Rejected(415, "capture document must be a PDF")), result)
        }
    }

    @Test
    fun `looks up statuses by client id`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""[{"client_id":"a","status":"posted","review_reasons":[]},
                {"client_id":"b","status":"discarded","review_reasons":[]}]"""))
            val result = InstanceClient(instance.pairing()).statuses(listOf("a", "b"))
            val statuses = (result as ApiResult.Success).value
            assertEquals(mapOf("a" to CaptureStatus.POSTED, "b" to CaptureStatus.DISCARDED), statuses.mapValues { it.value.status })
            assertEquals("/captures/status?client_ids=a,b", instance.server.takeRequest().path)
        }
    }

    @Test
    fun `unknown optional fields are absent from the details`() {
        TestInstance().use { instance ->
            instance.server.enqueue(json("""{"client_id":"${draft.clientId}","status":"posted"}""", 201))
            val minimal = draft.copy(partyId = null, partyName = "New Co", dueDate = null, externalReference = null,
                paymentKind = PaymentKind.UNPAID, cashAccountId = null)
            InstanceClient(instance.pairing()).upload(minimal, "%PDF-".toByteArray())
            val body = instance.server.takeRequest().body.readUtf8()
            assertTrue("\"party_name\":\"New Co\"" in body)
            assertTrue("\"payment_kind\":\"unpaid\"" in body)
            assertNull(Regex("\"cash_account_id\"").find(body))
        }
    }
}
