@file:OptIn(ExperimentalMaterial3Api::class)

package app.tallybadger.companion.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Card
import androidx.compose.material3.DatePicker
import androidx.compose.material3.DatePickerDialog
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.SnackbarHost
import androidx.compose.material3.SnackbarHostState
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.rememberDatePickerState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import app.tallybadger.companion.core.ApiError
import app.tallybadger.companion.core.InstanceKind
import app.tallybadger.companion.core.PaymentKind
import app.tallybadger.companion.data.CaptureEntity
import app.tallybadger.companion.logic.CaptureForm
import app.tallybadger.companion.logic.FailureText
import app.tallybadger.companion.logic.FormField
import app.tallybadger.companion.logic.HistoryStatus
import java.time.Instant
import java.time.LocalDate
import java.time.ZoneId
import java.time.ZoneOffset
import java.time.format.DateTimeFormatter
import java.time.format.FormatStyle

@Composable
fun AppScreen(vm: MainViewModel, scanQr: ((String) -> Unit) -> Unit, scanDocument: () -> Unit) {
    val snackbar = remember { SnackbarHostState() }
    val message by vm.message.collectAsState()
    LaunchedEffect(message) {
        message?.let {
            snackbar.showSnackbar(it)
            vm.dismissMessage()
        }
    }
    val pending by vm.pendingDownload.collectAsState()
    pending?.let { download ->
        AlertDialog(
            onDismissRequest = vm::cancelDownload,
            title = { Text("Download the app from ${download.host}?") },
            text = {
                Text(
                    "Only continue if ${download.host} is your own TallyBadger Instance. " +
                        "The app is checked before it can be installed.",
                )
            },
            confirmButton = { TextButton(onClick = vm::confirmDownload) { Text("Download") } },
            dismissButton = { TextButton(onClick = vm::cancelDownload) { Text("Cancel") } },
        )
    }
    val editor = vm.editor
    BackHandler(enabled = editor != null) { vm.closeEditor() }
    Scaffold(snackbarHost = { SnackbarHost(snackbar) }) { padding ->
        Column(Modifier.padding(padding).padding(16.dp)) {
            val paired by vm.paired.collectAsState()
            when {
                editor != null -> EditorScreen(vm, editor, scanDocument)
                paired == null -> UnpairedScreen(vm, scanQr)
                else -> HomeScreen(vm, scanQr)
            }
        }
    }
}

@Composable
private fun UnpairedScreen(vm: MainViewModel, scanQr: ((String) -> Unit) -> Unit) {
    val busy by vm.busy.collectAsState()
    Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
        Text("TallyBadger Companion", style = MaterialTheme.typography.headlineMedium)
        Text("This phone is not paired with a TallyBadger Instance yet.")
        Text(
            "On the desktop, open the API keys dialog, create a key with the phone preset and scan the QR code " +
                "it shows.",
        )
        Button(onClick = { scanQr { vm.pair(it) } }, enabled = busy == null, modifier = Modifier.fillMaxWidth()) {
            Text("Scan pairing code")
        }
        OutlinedButton(onClick = { scanQr { vm.onUpdateCode(it) } }, modifier = Modifier.fillMaxWidth()) {
            Text("Update app (scan download code)")
        }
        busy?.let { Text(it) }
        Text("Version ${vm.installed.name}", style = MaterialTheme.typography.bodySmall)
    }
}

@Composable
private fun HomeScreen(vm: MainViewModel, scanQr: ((String) -> Unit) -> Unit) {
    val paired by vm.paired.collectAsState()
    val captures by vm.captures.collectAsState()
    val syncState by vm.syncState.collectAsState()
    val offer by vm.updateOffer.collectAsState()
    val busy by vm.busy.collectAsState()
    var confirmUnpair by remember { mutableStateOf(false) }
    var toDelete by remember { mutableStateOf<String?>(null) }
    val info = paired?.info
    val failure = syncState.lastFailure
    val mustRepair = failure == ApiError.CertificateChanged || failure == ApiError.KeyRevoked

    LazyColumn(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        item {
            Card(Modifier.fillMaxWidth()) {
                Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    val kind = when (info?.kind) {
                        InstanceKind.PROD -> "Prod"
                        InstanceKind.UAT -> "UAT (not real books)"
                        else -> "Unknown kind"
                    }
                    Text("Paired with ${info?.name}", style = MaterialTheme.typography.titleMedium)
                    Text(kind)
                    Text("Last reached: ${syncState.lastReachedAt?.let(::formatInstant) ?: "never"}")
                    if (failure != null) Text(FailureText.of(failure), color = MaterialTheme.colorScheme.error)
                }
            }
        }
        if (offer != null) {
            item {
                Card(Modifier.fillMaxWidth()) {
                    Column(Modifier.padding(12.dp)) {
                        Text("App update available: ${offer?.name} (installed ${vm.installed.name})")
                    }
                }
            }
        }
        item {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                if (mustRepair) {
                    Button(onClick = { scanQr { vm.pair(it) } }, modifier = Modifier.fillMaxWidth()) {
                        Text("Scan pairing code (pair again)")
                    }
                }
                Button(onClick = { vm.startEditor(null) }, modifier = Modifier.fillMaxWidth()) { Text("New capture") }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(onClick = vm::syncNow, enabled = busy == null) { Text("Sync now") }
                    OutlinedButton(onClick = { vm.updateApp(null) }, enabled = busy == null) { Text("Update app") }
                    OutlinedButton(onClick = { confirmUnpair = true }) { Text("Unpair") }
                }
                busy?.let { Text(it) }
                Text("Captures (last 90 days)", style = MaterialTheme.typography.titleMedium)
                if (captures.isEmpty()) Text("Nothing captured yet.")
            }
        }
        items(captures, key = { it.clientId }) { row ->
            CaptureRow(row, onEdit = { vm.startEditor(row.clientId) }, onDelete = { toDelete = row.clientId })
        }
        item { Text("Version ${vm.installed.name}", style = MaterialTheme.typography.bodySmall) }
    }

    if (confirmUnpair) {
        AlertDialog(
            onDismissRequest = { confirmUnpair = false },
            title = { Text("Unpair this phone?") },
            text = {
                Text("This deletes the key and the cached accounts and parties. Captures still waiting stay on the phone.")
            },
            confirmButton = { TextButton(onClick = { confirmUnpair = false; vm.unpair() }) { Text("Unpair") } },
            dismissButton = { TextButton(onClick = { confirmUnpair = false }) { Text("Cancel") } },
        )
    }
    toDelete?.let { id ->
        AlertDialog(
            onDismissRequest = { toDelete = null },
            title = { Text("Delete this Capture?") },
            text = { Text("The photo and details are removed from the phone.") },
            confirmButton = { TextButton(onClick = { toDelete = null; vm.delete(id) }) { Text("Delete") } },
            dismissButton = { TextButton(onClick = { toDelete = null }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun CaptureRow(row: CaptureEntity, onEdit: () -> Unit, onDelete: () -> Unit) {
    val status = HistoryStatus.of(row.localStateValue(), row.remoteStatusValue())
    Card(Modifier.fillMaxWidth().let { if (status.editable) it.clickable(onClick = onEdit) else it }) {
        Column(Modifier.padding(12.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Text("${row.summary}  -  ${row.amount}", style = MaterialTheme.typography.titleSmall)
            Text("${row.partyName ?: "Party #${row.partyId}"}, ${row.billDate}")
            Text(status.label)
            row.message?.let { Text(it, color = MaterialTheme.colorScheme.error) }
            if (status == HistoryStatus.IN_REVIEW) row.reasons().forEach { Text("- ${it.message}") }
            if (status.editable) {
                Row {
                    TextButton(onClick = onEdit) { Text("Edit") }
                    TextButton(onClick = onDelete) { Text("Delete") }
                }
            }
        }
    }
}

@Composable
private fun EditorScreen(vm: MainViewModel, m: EditorModel, scanDocument: () -> Unit) {
    val cache by vm.cache.collectAsState()
    var pickParty by remember { mutableStateOf(false) }
    var pickExpense by remember { mutableStateOf(false) }
    var pickCash by remember { mutableStateOf(false) }
    val expense = CaptureForm.expenseAccounts(cache, m.expenseAccountId)
    val cash = CaptureForm.cashAccounts(cache, m.cashAccountId)
    val parties = CaptureForm.parties(cache, m.partyId)

    Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(8.dp)) {
        Text(if (m.isNew) "New capture" else "Edit capture", style = MaterialTheme.typography.headlineSmall)
        if (cache == null) {
            Text("The account and party lists have not been downloaded yet. You can still type a new party name.")
        }
        OutlinedButton(onClick = scanDocument, modifier = Modifier.fillMaxWidth()) {
            Text(if (m.pageCount == null) "Scan bill" else "Rescan bill (${m.pageCount} page(s) saved)")
        }
        Error(m, FormField.DOCUMENT)

        Picker("Party", parties.firstOrNull { it.id == m.partyId }?.name ?: m.partyName.ifBlank { "" }) { pickParty = true }
        Error(m, FormField.PARTY)
        Picker("Expense account", expense.firstOrNull { it.id == m.expenseAccountId }?.name.orEmpty()) { pickExpense = true }
        Error(m, FormField.EXPENSE_ACCOUNT)

        OutlinedTextField(
            value = m.amount, onValueChange = { m.amount = it }, label = { Text("Amount") }, singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Error(m, FormField.AMOUNT)
        DateField("Bill date", m.billDate, required = true) { m.billDate = it }
        Error(m, FormField.BILL_DATE)
        DateField("Due date (optional)", m.dueDate, required = false) { m.dueDate = it }
        Error(m, FormField.DUE_DATE)
        OutlinedTextField(
            value = m.summary, onValueChange = { m.summary = it }, label = { Text("Summary") },
            modifier = Modifier.fillMaxWidth(),
        )
        Error(m, FormField.SUMMARY)
        OutlinedTextField(
            value = m.externalReference, onValueChange = { m.externalReference = it },
            label = { Text("Invoice number or reference (optional)") }, singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )

        Text("Payment", style = MaterialTheme.typography.titleSmall)
        listOf(
            PaymentKind.UNPAID to "Not yet paid",
            PaymentKind.CARD_OR_TRANSFER to "Paid by card or bank transfer",
            PaymentKind.CASH to "Paid in cash",
        ).forEach { (kind, label) ->
            Row(Modifier.fillMaxWidth().clickable { m.paymentKind = kind }, verticalAlignment = Alignment.CenterVertically) {
                RadioButton(selected = m.paymentKind == kind, onClick = { m.paymentKind = kind })
                Text(label)
            }
        }
        if (m.paymentKind == PaymentKind.CASH) {
            Picker("Cash account", cash.firstOrNull { it.id == m.cashAccountId }?.name.orEmpty()) { pickCash = true }
            Error(m, FormField.CASH_ACCOUNT)
        }

        Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Button(onClick = vm::saveEditor) { Text("Save") }
            OutlinedButton(onClick = vm::closeEditor) { Text("Cancel") }
        }
    }

    if (pickParty) {
        PartyDialog(
            names = parties.map { it.id to it.name }, typed = m.partyName,
            onPick = { id -> m.partyId = id; m.partyName = ""; pickParty = false },
            onNew = { name -> m.partyId = null; m.partyName = name; pickParty = false },
            onDismiss = { pickParty = false },
        )
    }
    if (pickExpense) {
        ListDialog("Expense account", expense.map { it.id to it.name }, { m.expenseAccountId = it; pickExpense = false }) {
            pickExpense = false
        }
    }
    if (pickCash) {
        ListDialog("Cash account", cash.map { it.id to it.name }, { m.cashAccountId = it; pickCash = false }) {
            pickCash = false
        }
    }
}

@Composable
private fun Error(m: EditorModel, field: FormField) {
    m.errors[field]?.let { Text(it, color = MaterialTheme.colorScheme.error, style = MaterialTheme.typography.bodySmall) }
}

@Composable
private fun Picker(label: String, value: String, onClick: () -> Unit) {
    Card(Modifier.fillMaxWidth().clickable(onClick = onClick)) {
        Column(Modifier.padding(12.dp)) {
            Text(label, style = MaterialTheme.typography.labelMedium)
            Text(value.ifBlank { "Tap to choose" })
        }
    }
}

@Composable
private fun ListDialog(title: String, options: List<Pair<Long, String>>, onPick: (Long) -> Unit, onDismiss: () -> Unit) {
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(title) },
        text = {
            if (options.isEmpty()) Text("Nothing to choose from yet. Sync with the Instance first.")
            else LazyColumn { items(options) { (id, name) -> TextButton(onClick = { onPick(id) }) { Text(name) } } }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun PartyDialog(
    names: List<Pair<Long, String>>,
    typed: String,
    onPick: (Long) -> Unit,
    onNew: (String) -> Unit,
    onDismiss: () -> Unit,
) {
    var query by remember { mutableStateOf(typed) }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Party") },
        text = {
            Column {
                OutlinedTextField(value = query, onValueChange = { query = it }, label = { Text("Search or type a new name") })
                LazyColumn(Modifier.weight(1f, fill = false)) {
                    items(names.filter { it.second.contains(query.trim(), ignoreCase = true) }) { (id, name) ->
                        TextButton(onClick = { onPick(id) }) { Text(name) }
                    }
                }
            }
        },
        confirmButton = {
            if (query.isNotBlank()) TextButton(onClick = { onNew(query.trim()) }) { Text("Use \"${query.trim()}\" as a new party") }
        },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}

@Composable
private fun DateField(label: String, value: LocalDate?, required: Boolean, onChange: (LocalDate?) -> Unit) {
    var open by remember { mutableStateOf(false) }
    Card(Modifier.fillMaxWidth().clickable { open = true }) {
        Column(Modifier.padding(12.dp)) {
            Text(label, style = MaterialTheme.typography.labelMedium)
            Text(value?.toString() ?: "Tap to choose")
        }
    }
    if (open) {
        val state = rememberDatePickerState(
            initialSelectedDateMillis = value?.atStartOfDay(ZoneOffset.UTC)?.toInstant()?.toEpochMilli(),
        )
        DatePickerDialog(
            onDismissRequest = { open = false },
            confirmButton = {
                TextButton(onClick = {
                    state.selectedDateMillis?.let { onChange(Instant.ofEpochMilli(it).atZone(ZoneOffset.UTC).toLocalDate()) }
                    open = false
                }) { Text("OK") }
            },
            dismissButton = {
                Row {
                    if (!required) TextButton(onClick = { onChange(null); open = false }) { Text("Clear") }
                    TextButton(onClick = { open = false }) { Text("Cancel") }
                }
            },
        ) { DatePicker(state = state) }
    }
}

private fun formatInstant(at: Instant): String =
    DateTimeFormatter.ofLocalizedDateTime(FormatStyle.MEDIUM, FormatStyle.SHORT).format(at.atZone(ZoneId.systemDefault()))
