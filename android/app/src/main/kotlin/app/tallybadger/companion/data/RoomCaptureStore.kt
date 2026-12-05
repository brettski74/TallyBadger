package app.tallybadger.companion.data

import app.tallybadger.companion.core.CaptureDraft
import app.tallybadger.companion.core.CaptureStatusEntry
import app.tallybadger.companion.core.CaptureStore
import app.tallybadger.companion.core.LocalState
import app.tallybadger.companion.core.ReferenceCache
import app.tallybadger.companion.core.SyncState
import app.tallybadger.companion.core.UploadReceipt
import java.io.File
import java.time.Instant

/** The sync engine's store on the phone: rows in Room, one PDF file per Capture in private app storage. */
class RoomCaptureStore(private val dao: CaptureDao, private val documents: File) : CaptureStore {
    init {
        documents.mkdirs()
    }

    private fun file(clientId: String) = File(documents, "$clientId.pdf")

    override fun waiting(): List<CaptureDraft> = dao.waiting().map { it.toDraft() }

    override fun document(clientId: String): ByteArray? = file(clientId).takeIf { it.isFile }?.readBytes()

    override fun replaceDocument(clientId: String, pdf: ByteArray) = writeAtomically(file(clientId), pdf)

    override fun markUploaded(clientId: String, receipt: UploadReceipt, at: Instant) {
        val row = dao.get(clientId) ?: return
        dao.put(row.uploaded(receipt.status, receipt.reviewReasons, at))
        file(clientId).delete()
    }

    override fun markBlocked(clientId: String, state: LocalState, message: String) {
        val row = dao.get(clientId) ?: return
        dao.put(row.copy(localState = state.name, message = message))
    }

    override fun uploadedAwaitingFinalStatus(): List<String> = dao.awaitingFinalStatus()

    override fun updateStatus(clientId: String, entry: CaptureStatusEntry) {
        val row = dao.get(clientId) ?: return
        dao.put(
            row.copy(
                remoteStatus = entry.status.wire,
                reasonsJson = CaptureEntity.encodeReasons(entry.reviewReasons),
            ),
        )
    }

    override fun purgeUploadedBefore(cutoff: Instant) = dao.purgeUploadedBefore(cutoff.toEpochMilli())

    override fun loadCache(): ReferenceCache? = dao.value(CACHE)?.let(StateCodec::decodeCache)

    override fun saveCache(cache: ReferenceCache) = dao.putValue(StateValue(CACHE, StateCodec.encodeCache(cache)))

    override fun loadSyncState(): SyncState =
        dao.value(SYNC)?.let(StateCodec::decodeSyncState) ?: SyncState()

    override fun saveSyncState(state: SyncState) =
        dao.putValue(StateValue(SYNC, StateCodec.encodeSyncState(state)))

    // Operations for the screens, not the sync engine.

    /** Saves a new or edited Capture; a non-null [pdf] replaces its document. The Capture goes back to waiting. */
    fun save(draft: CaptureDraft, pdf: ByteArray?) {
        if (pdf != null) writeAtomically(file(draft.clientId), pdf)
        val path = file(draft.clientId).takeIf { it.isFile }?.absolutePath
        dao.put(CaptureEntity.from(draft, path))
    }

    fun delete(clientId: String) {
        dao.delete(clientId)
        file(clientId).delete()
    }

    fun get(clientId: String): CaptureEntity? = dao.get(clientId)

    fun waitingCount(): Int = dao.waitingCount()

    /** Forgets the pick lists, the last sync record and the offered version (unpairing). Captures stay. */
    fun clearReferenceData() = dao.clearValues()

    /** `{version_name, version_code}` as last read from the Instance, or null when none is offered. */
    fun saveOfferedVersion(json: String?) {
        if (json == null) dao.deleteValue(OFFERED) else dao.putValue(StateValue(OFFERED, json))
    }

    fun observeAll() = dao.observeAll()

    fun observeCache() = dao.observeValue(CACHE)

    fun observeSyncState() = dao.observeValue(SYNC)

    fun observeOfferedVersion() = dao.observeValue(OFFERED)

    private fun writeAtomically(target: File, bytes: ByteArray) {
        val temp = File(target.parentFile, target.name + ".tmp")
        temp.writeBytes(bytes)
        check(temp.renameTo(target)) { "Could not save the document" }
    }

    private companion object {
        const val CACHE = "cache"
        const val SYNC = "sync"
        const val OFFERED = "offered_version"
    }
}
