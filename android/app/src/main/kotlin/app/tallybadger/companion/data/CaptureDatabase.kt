package app.tallybadger.companion.data

import android.content.Context
import androidx.room.Dao
import androidx.room.Database
import androidx.room.Insert
import androidx.room.OnConflictStrategy
import androidx.room.Query
import androidx.room.Room
import androidx.room.RoomDatabase
import kotlinx.coroutines.flow.Flow

@Dao
interface CaptureDao {
    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun put(row: CaptureEntity)

    @Query("SELECT * FROM captures WHERE clientId = :id")
    fun get(id: String): CaptureEntity?

    @Query("SELECT * FROM captures ORDER BY capturedAt DESC")
    fun observeAll(): Flow<List<CaptureEntity>>

    @Query("SELECT * FROM captures WHERE localState = 'WAITING'")
    fun waiting(): List<CaptureEntity>

    @Query("SELECT COUNT(*) FROM captures WHERE localState = 'WAITING'")
    fun waitingCount(): Int

    @Query("SELECT clientId FROM captures WHERE localState = 'UPLOADED' AND remoteStatus = 'pending_review'")
    fun awaitingFinalStatus(): List<String>

    @Query("DELETE FROM captures WHERE clientId = :id")
    fun delete(id: String)

    @Query("DELETE FROM captures WHERE localState = 'UPLOADED' AND uploadedAt < :cutoffMillis")
    fun purgeUploadedBefore(cutoffMillis: Long)

    @Query("SELECT json FROM state_values WHERE name = :name")
    fun value(name: String): String?

    @Insert(onConflict = OnConflictStrategy.REPLACE)
    fun putValue(value: StateValue)

    @Query("SELECT json FROM state_values WHERE name = :name")
    fun observeValue(name: String): Flow<String?>

    @Query("DELETE FROM state_values WHERE name = :name")
    fun deleteValue(name: String)

    @Query("DELETE FROM state_values")
    fun clearValues()
}

@Database(entities = [CaptureEntity::class, StateValue::class], version = 1, exportSchema = true)
abstract class CaptureDatabase : RoomDatabase() {
    abstract fun dao(): CaptureDao

    companion object {
        fun open(context: Context): CaptureDatabase =
            Room.databaseBuilder(context, CaptureDatabase::class.java, "captures.db").build()
    }
}
