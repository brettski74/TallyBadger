package app.tallybadger.companion.sync

import android.Manifest
import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.os.Build
import app.tallybadger.companion.R
import app.tallybadger.companion.core.SyncReport
import app.tallybadger.companion.logic.ProblemAlert
import app.tallybadger.companion.logic.SyncAlerts
import app.tallybadger.companion.logic.SyncNotice
import app.tallybadger.companion.ui.MainActivity
import java.time.Instant

/**
 * The app's notifications, all about sync: what uploaded (and whether any went to review), Captures the owner
 * must retake or fix, and sync having stopped (certificate changed, key revoked or short of a Permission, or the
 * Instance not answering for days). Silent without the notification permission.
 */
object SyncNotifier {
    private const val RESULTS = "sync"
    private const val PROBLEMS = "sync-problems"
    private const val UPLOADED_ID = 1
    private const val STOPPED_ID = 2
    private const val NEEDS_OWNER_ID = 3
    private const val PREFS = "sync-alerts"
    private const val SHOWN_PROBLEM = "shown-problem"

    fun show(context: Context, report: SyncReport, waiting: Int, lastReachedAt: Instant?) {
        val prefs = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE)
        val shown = prefs.getString(SHOWN_PROBLEM, null)
        val problem = SyncAlerts.problem(report, waiting, lastReachedAt, Instant.now())
        val alert = SyncAlerts.alert(report, problem, shown)
        if (!allowed(context)) return
        val manager = context.getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(RESULTS, context.getString(R.string.channel_sync), NotificationManager.IMPORTANCE_DEFAULT),
        )
        manager.createNotificationChannel(
            NotificationChannel(PROBLEMS, context.getString(R.string.channel_problems), NotificationManager.IMPORTANCE_HIGH),
        )
        SyncNotice.of(report)?.let { manager.notify(UPLOADED_ID, build(context, RESULTS, it)) }
        SyncAlerts.needsOwner(report)?.let { manager.notify(NEEDS_OWNER_ID, build(context, PROBLEMS, it)) }
        when (alert) {
            is ProblemAlert.Show -> {
                manager.notify(STOPPED_ID, build(context, PROBLEMS, alert.problem.text))
                prefs.edit().putString(SHOWN_PROBLEM, alert.problem.key).apply()
            }
            ProblemAlert.Clear -> {
                manager.cancel(STOPPED_ID)
                prefs.edit().remove(SHOWN_PROBLEM).apply()
            }
            ProblemAlert.Keep -> Unit
        }
    }

    private fun allowed(context: Context): Boolean = Build.VERSION.SDK_INT < 33 ||
        context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) == PackageManager.PERMISSION_GRANTED

    private fun build(context: Context, channel: String, text: String): Notification {
        val open = PendingIntent.getActivity(
            context, 0, Intent(context, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE,
        )
        return Notification.Builder(context, channel)
            .setSmallIcon(R.drawable.ic_stat_companion)
            .setContentTitle(context.getString(R.string.app_name))
            .setContentText(text)
            .setStyle(Notification.BigTextStyle().bigText(text))
            .setContentIntent(open)
            .setAutoCancel(true)
            .build()
    }
}
