package app.tallybadger.companion.core

import okhttp3.mockwebserver.Dispatcher
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.RecordedRequest
import okhttp3.mockwebserver.SocketPolicy
import java.time.Duration
import java.time.Instant
import kotlin.test.AfterTest
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue

class SyncEngineTest {
    private val t0 = Instant.parse("2026-12-01T08:00:00Z")
    private val clock = MutableClock(t0.plus(Duration.ofDays(1)))
    private val instance = TestInstance()
    private val store = InMemoryCaptureStore()
    private val compressor = object : PdfCompressor {
        var calls = 0
        var result: ByteArray? = null
        override fun compress(pdf: ByteArray, maxBytes: Long): ByteArray? { calls++; return result }
    }
    private val engine get() = SyncEngine(InstanceClient(instance.pairing()), store, clock, compressor)

    @AfterTest fun tearDown() = instance.close()

    private fun uploadedClientIds(): List<String> = generateSequence { instance.server.takeRequest(10, java.util.concurrent.TimeUnit.MILLISECONDS) }
        .filter { it.path == "/captures" }
        .map { Regex(""""client_id":"([^"]+)"""").find(it.body.readUtf8())!!.groupValues[1] }
        .toList()

    private fun accountsBody() = """[{"id":12,"name":"Repairs","type":"expense","is_active":true}]"""
    private fun partiesBody() = """[{"id":7,"name":"Acme","role":"vendor","is_active":true}]"""
    private fun settingsBody(limit: Long = 5_000_000) = """{"max_attachment_upload_bytes":$limit}"""

    /** An Instance that posts every capture and serves reference data, with per-test overrides. */
    private fun serve(
        uploadStatus: String = "posted", limit: Long = 5_000_000,
        statuses: (List<String>) -> String = { ids -> "[" + ids.joinToString(",") { """{"client_id":"$it","status":"posted"}""" } + "]" },
        onUpload: (RecordedRequest) -> MockResponse? = { null },
    ) {
        instance.server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path!!
                return when {
                    path == "/captures" -> onUpload(request) ?: run {
                        val id = Regex(""""client_id":"([^"]+)"""").find(request.body.clone().readUtf8())!!.groupValues[1]
                        json("""{"client_id":"$id","status":"$uploadStatus","review_reasons":[]}""", 201)
                    }
                    path.startsWith("/captures/status") -> json(statuses(path.substringAfter("client_ids=").split(",")))
                    path == "/accounts" -> json(accountsBody())
                    path == "/parties" -> json(partiesBody())
                    path == "/ledger-settings" -> json(settingsBody(limit))
                    else -> MockResponse().setResponseCode(404)
                }
            }
        }
    }

    private fun json(body: String, code: Int = 200) =
        MockResponse().setResponseCode(code).setHeader("Content-Type", "application/json").setBody(body)

    private fun paths() = generateSequence { instance.server.takeRequest(10, java.util.concurrent.TimeUnit.MILLISECONDS) }.map { it.path!! }.toList()

    // --- queue and idempotent retry --------------------------------------------------------

    @Test
    fun `uploads captures oldest first`() {
        store.add(draft("newest", t0.plusSeconds(300)))
        store.add(draft("oldest", t0))
        store.add(draft("middle", t0.plusSeconds(100)))
        serve()

        val report = engine.sync()

        assertEquals(listOf("oldest", "middle", "newest"), uploadedClientIds())
        assertEquals(3, report.uploaded)
        assertEquals(SyncOutcome.Reached, report.outcome)
    }

    @Test
    fun `a dropped connection leaves the capture and its image and the retry reuses the client id`() {
        store.add(draft("c1", t0))
        store.add(draft("c2", t0.plusSeconds(1)))
        serve(onUpload = { MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST) })

        val first = engine.sync()

        assertTrue((first.outcome as SyncOutcome.Failed).error is ApiError.Unreachable)
        assertEquals(LocalState.WAITING, store.row("c1").state)
        assertNotNull(store.row("c1").document)
        assertEquals(listOf("c1"), uploadedClientIds(), "stops at the first failure, keeping order")

        serve()
        val second = engine.sync()

        assertEquals(listOf("c1", "c2"), uploadedClientIds(), "c1 is resent with the same client id")
        assertEquals(2, second.uploaded)
    }

    @Test
    fun `the local image is deleted only after the Instance confirms the upload`() {
        store.add(draft("c1", t0))
        serve(onUpload = { json("""{"detail":"boom"}""", 500) })
        engine.sync()
        assertNotNull(store.row("c1").document)
        assertEquals(LocalState.WAITING, store.row("c1").state)

        serve(uploadStatus = "pending_review")
        engine.sync()
        assertNull(store.row("c1").document)
        assertEquals(LocalState.UPLOADED, store.row("c1").state)
    }

    @Test
    fun `an upload answered 200 for an already known client id also counts as confirmed`() {
        store.add(draft("c1", t0))
        serve(onUpload = { json("""{"client_id":"c1","status":"posted","review_reasons":[]}""", 200) })
        engine.sync()
        assertNull(store.row("c1").document)
        assertEquals(CaptureStatus.POSTED, store.row("c1").status)
    }

    @Test
    fun `an upload the Instance refuses is blocked for the owner to fix and the queue moves on`() {
        store.add(draft("bad", t0))
        store.add(draft("good", t0.plusSeconds(1)))
        serve(onUpload = { req ->
            if ("\"bad\"" in req.body.clone().readUtf8()) json("""{"detail":"expense account is inactive"}""", 422) else null
        })

        val report = engine.sync()

        assertEquals(LocalState.REJECTED, store.row("bad").state)
        assertEquals("expense account is inactive", store.row("bad").blockedMessage)
        assertNotNull(store.row("bad").document, "image kept so the owner can fix and resend")
        assertEquals(LocalState.UPLOADED, store.row("good").state)
        assertEquals(1, report.uploaded)
        assertEquals(1, report.blocked)
    }

    @Test
    fun `captures sent to review are counted`() {
        store.add(draft("c1", t0))
        serve(uploadStatus = "pending_review")
        val report = engine.sync()
        assertEquals(1, report.sentToReview)
    }

    @Test
    fun `a revoked key stops the sync and is reported`() {
        store.add(draft("c1", t0))
        serve(onUpload = { json("""{"detail":"Invalid API key"}""", 401) })
        val report = engine.sync()
        assertEquals(SyncOutcome.Failed(ApiError.KeyRevoked), report.outcome)
        assertEquals(ApiError.KeyRevoked, store.loadSyncState().lastFailure)
        assertNotNull(store.row("c1").document)
    }

    @Test
    fun `a changed certificate is reported and nothing is sent`() {
        store.add(draft("c1", t0))
        val wrongPin = TestInstance.publicKeyHashOf(TestInstance.selfSigned())
        val report = SyncEngine(InstanceClient(instance.pairing(pinned = wrongPin)), store, clock, compressor).sync()
        assertEquals(SyncOutcome.Failed(ApiError.CertificateChanged), report.outcome)
        assertEquals(0, instance.server.requestCount)
        assertNotNull(store.row("c1").document)
    }

    // --- size limit ------------------------------------------------------------------------

    @Test
    fun `compresses an oversize PDF to the limit read at last sync before uploading`() {
        store.saveCache(ReferenceCache(emptyList(), emptyList(), uploadLimitBytes = 100, refreshedAt = clock.instant()))
        store.add(draft("big", t0), document = ByteArray(500) { 1 })
        compressor.result = ByteArray(80) { 2 }
        serve()

        engine.sync()

        assertEquals(1, compressor.calls)
        assertEquals(LocalState.UPLOADED, store.row("big").state)
        assertTrue(instance.server.takeRequest().path == "/captures")
    }

    @Test
    fun `asks for a retake when the PDF still cannot fit`() {
        store.saveCache(ReferenceCache(emptyList(), emptyList(), uploadLimitBytes = 100, refreshedAt = clock.instant()))
        store.add(draft("big", t0), document = ByteArray(500))
        store.add(draft("small", t0.plusSeconds(1)), document = ByteArray(50))
        compressor.result = ByteArray(300)
        serve()

        val report = engine.sync()

        assertEquals(LocalState.NEEDS_RETAKE, store.row("big").state)
        assertNotNull(store.row("big").document)
        assertEquals(LocalState.UPLOADED, store.row("small").state)
        assertEquals(1, report.blocked)
        assertEquals(listOf("small"), uploadedClientIds())
    }

    @Test
    fun `does not compress a PDF that already fits`() {
        store.saveCache(ReferenceCache(emptyList(), emptyList(), uploadLimitBytes = 1000, refreshedAt = clock.instant()))
        store.add(draft("ok", t0), document = ByteArray(500))
        serve()
        engine.sync()
        assertEquals(0, compressor.calls)
    }

    // --- status refresh --------------------------------------------------------------------

    @Test
    fun `refreshes the status of captures still awaiting review and leaves final ones alone`() {
        store.add(draft("review", t0))
        store.add(draft("done", t0.plusSeconds(1)))
        serve(uploadStatus = "pending_review")
        engine.sync()
        // "done" was posted automatically on a later run; "review" gets approved on the desktop.
        store.updateStatus("done", CaptureStatusEntry(CaptureStatus.POSTED, emptyList()))
        paths()
        serve(statuses = { ids -> "[" + ids.joinToString(",") { """{"client_id":"$it","status":"discarded","review_reasons":[]}""" } + "]" })

        clock.advance(Duration.ofMinutes(5))
        engine.sync(manual = true)

        assertEquals(CaptureStatus.DISCARDED, store.row("review").status)
        assertEquals(CaptureStatus.POSTED, store.row("done").status)
        val statusCall = paths().single { it.startsWith("/captures/status") }
        assertEquals("/captures/status?client_ids=review", statusCall)
    }

    @Test
    fun `a background run refreshes statuses hourly while uploaded captures are in review`() {
        store.add(draft("review", t0))
        serve(uploadStatus = "pending_review")
        engine.sync()
        paths()
        serve(statuses = { ids -> "[" + ids.joinToString(",") { """{"client_id":"$it","status":"posted","review_reasons":[]}""" } + "]" })

        clock.advance(Duration.ofMinutes(30))
        assertEquals(SyncOutcome.Idle, engine.sync().outcome)
        assertEquals(CaptureStatus.PENDING_REVIEW, store.row("review").status)

        clock.advance(Duration.ofMinutes(31))
        assertEquals(SyncOutcome.Reached, engine.sync().outcome)
        assertEquals(CaptureStatus.POSTED, store.row("review").status)
        // Nothing left in review: the next background run has nothing to do.
        clock.advance(Duration.ofHours(2))
        assertEquals(SyncOutcome.Idle, engine.sync().outcome)
    }

    @Test
    fun `forgets uploaded captures after 90 days`() {
        store.add(draft("old", t0))
        serve()
        engine.sync()
        paths()
        clock.advance(Duration.ofDays(91))
        engine.sync(manual = true)
        assertTrue("old" !in store.rows)
    }

    // --- reachability and cache refresh ----------------------------------------------------

    @Test
    fun `a successful call records when the Instance was last reached and clears the last failure`() {
        store.saveSyncState(SyncState(lastFailure = ApiError.Unreachable("offline"), lastAttemptAt = t0))
        serve()
        engine.sync(manual = true)
        val state = store.loadSyncState()
        assertEquals(clock.instant(), state.lastReachedAt)
        assertEquals(clock.instant(), state.lastAttemptAt)
        assertNull(state.lastFailure)
    }

    @Test
    fun `refreshes accounts parties and the upload limit after a successful upload`() {
        store.saveCache(ReferenceCache(emptyList(), emptyList(), 10_000, refreshedAt = clock.instant()))
        store.add(draft("c1", t0))
        serve(limit = 777)

        engine.sync()

        val cache = store.loadCache()!!
        assertEquals(listOf(Account(12, "Repairs", "expense", true)), cache.accounts)
        assertEquals(listOf(7L), cache.parties.map { it.id })
        assertEquals(777L, cache.uploadLimitBytes)
        assertEquals(clock.instant(), cache.refreshedAt)
    }

    @Test
    fun `with nothing waiting a scheduled sync refreshes the cache only once a day`() {
        serve()
        val first = engine.sync()
        assertTrue(first.cacheRefreshed, "no cache yet")
        paths()

        clock.advance(Duration.ofHours(23))
        val tooSoon = engine.sync()
        assertEquals(false, tooSoon.cacheRefreshed)
        assertEquals(emptyList(), paths(), "no network traffic at all")

        clock.advance(Duration.ofHours(2))
        val due = engine.sync()
        assertTrue(due.cacheRefreshed)
        assertEquals(listOf("/accounts", "/parties", "/ledger-settings"), paths())
    }

    @Test
    fun `Sync now refreshes the cache even when it is fresh`() {
        serve()
        engine.sync()
        paths()
        clock.advance(Duration.ofMinutes(1))
        assertTrue(engine.sync(manual = true).cacheRefreshed)
    }

    @Test
    fun `a failed cache refresh after a good upload keeps the upload and reports the failure`() {
        store.add(draft("c1", t0))
        instance.server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest) =
                if (request.path == "/captures") json("""{"client_id":"c1","status":"posted"}""", 201)
                else MockResponse().setResponseCode(503)
        }
        val report = engine.sync()
        assertEquals(1, report.uploaded)
        assertEquals(LocalState.UPLOADED, store.row("c1").state)
        assertEquals(SyncOutcome.Failed(ApiError.ServerError(503)), report.outcome)
    }
}
