package app.tallybadger.companion.data

import app.tallybadger.companion.core.Account
import app.tallybadger.companion.core.Party
import app.tallybadger.companion.core.ReferenceCache
import app.tallybadger.companion.core.SyncState
import app.tallybadger.companion.logic.ApiErrorCodec
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json
import java.time.Instant

/** JSON text for the pick lists and the last-sync record, so the database needs no table per shape. */
object StateCodec {
    private val json = Json { ignoreUnknownKeys = true }

    @Serializable
    private data class AccountDto(val id: Long, val name: String, val type: String, val active: Boolean)

    @Serializable
    private data class PartyDto(val id: Long, val name: String, val role: String, val active: Boolean, val expense: Long?)

    @Serializable
    private data class CacheDto(
        val accounts: List<AccountDto>,
        val parties: List<PartyDto>,
        val limit: Long,
        val refreshedAt: Long,
    )

    @Serializable
    private data class SyncDto(val attempt: Long? = null, val reached: Long? = null, val failure: String? = null)

    fun encodeCache(c: ReferenceCache): String = json.encodeToString(
        CacheDto.serializer(),
        CacheDto(
            c.accounts.map { AccountDto(it.id, it.name, it.type, it.isActive) },
            c.parties.map { PartyDto(it.id, it.name, it.role, it.isActive, it.defaultExpenseAccountId) },
            c.uploadLimitBytes, c.refreshedAt.toEpochMilli(),
        ),
    )

    fun decodeCache(text: String): ReferenceCache = json.decodeFromString(CacheDto.serializer(), text).let { d ->
        ReferenceCache(
            d.accounts.map { Account(it.id, it.name, it.type, it.active) },
            d.parties.map { Party(it.id, it.name, it.role, it.active, it.expense) },
            d.limit, Instant.ofEpochMilli(d.refreshedAt),
        )
    }

    fun encodeSyncState(s: SyncState): String = json.encodeToString(
        SyncDto.serializer(),
        SyncDto(s.lastAttemptAt?.toEpochMilli(), s.lastReachedAt?.toEpochMilli(), s.lastFailure?.let(ApiErrorCodec::encode)),
    )

    fun decodeSyncState(text: String): SyncState = json.decodeFromString(SyncDto.serializer(), text).let { d ->
        SyncState(
            d.attempt?.let(Instant::ofEpochMilli), d.reached?.let(Instant::ofEpochMilli),
            ApiErrorCodec.decode(d.failure),
        )
    }
}
