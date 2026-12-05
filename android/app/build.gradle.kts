import java.time.LocalDateTime
import java.util.Base64
import java.time.format.DateTimeFormatter
import java.time.temporal.ChronoUnit

plugins {
    id("com.android.application")
    kotlin("android")
    kotlin("plugin.serialization")
    kotlin("plugin.compose")
    id("com.google.devtools.ksp")
}

// Every image build (Dockerfile) builds the app. Its version name is the image's release (a Release name such as
// 20261205-0130, or a PR tag such as pr-374), and its version code is the whole minutes from 2020-01-01 UTC to the
// build time COMPANION_APP_BUILT_AT (YYYYMMDD-HHMM, UTC; a Release passes its own name, ADR-0002). So each later build
// upgrades the earlier one, whether it is a Release or a PR image. Plain Gradle builds without these are "dev", code 1.
fun buildEnv(name: String): String? = providers.environmentVariable(name).orNull?.takeIf { it.isNotBlank() }
val builtAt: String? = buildEnv("COMPANION_APP_BUILT_AT")
val appVersionName: String = buildEnv("COMPANION_APP_VERSION_NAME") ?: "dev"
val appVersionCode: Int = builtAt?.let {
    val at = LocalDateTime.parse(it, DateTimeFormatter.ofPattern("yyyyMMdd-HHmm"))
    val minutes = ChronoUnit.MINUTES.between(LocalDateTime.of(2020, 1, 1, 0, 0), at)
    require(minutes in 2..Int.MAX_VALUE.toLong()) { "Build time $it is outside the version code range" }
    minutes.toInt()
} ?: 1

// Release signing: the owner's keystore from the environment (CI secrets); otherwise the debug key.
// COMPANION_APP_SIGNING=required (Release and PR images) fails the build instead of falling back to the debug key.
fun signingEnv(name: String): String? = buildEnv(name)
val keystoreBase64: String? = signingEnv("COMPANION_APP_KEYSTORE_BASE64")
if (buildEnv("COMPANION_APP_SIGNING") == "required") {
    val missing = listOf(
        "COMPANION_APP_KEYSTORE_BASE64", "COMPANION_APP_KEYSTORE_PASSWORD", "COMPANION_APP_KEY_ALIAS", "COMPANION_APP_KEY_PASSWORD",
    ).filter { signingEnv(it) == null }
    if (missing.isNotEmpty()) {
        throw GradleException(
            "Companion app signing is required but these are missing or empty: ${missing.joinToString()}. " +
                "Pass them to the image build as BuildKit secrets (see README, \"Companion app releases\").",
        )
    }
}
val keystoreFile: File = layout.buildDirectory.file("signing/release.keystore").get().asFile

android {
    namespace = "app.tallybadger.companion"
    compileSdk = 36

    defaultConfig {
        applicationId = "app.tallybadger.companion"
        minSdk = 26
        targetSdk = 36
        versionCode = appVersionCode
        versionName = appVersionName
    }

    signingConfigs {
        if (keystoreBase64 != null) {
            create("release") {
                storeFile = keystoreFile
                storePassword = signingEnv("COMPANION_APP_KEYSTORE_PASSWORD")
                keyAlias = signingEnv("COMPANION_APP_KEY_ALIAS")
                keyPassword = signingEnv("COMPANION_APP_KEY_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.findByName("release") ?: signingConfigs.getByName("debug")
        }
    }

    buildFeatures {
        compose = true
        buildConfig = true
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint { abortOnError = false }
    testOptions { unitTests.isReturnDefaultValues = true }
}

kotlin { jvmToolchain(17) }

ksp { arg("room.schemaLocation", "$projectDir/schemas") }

dependencies {
    implementation(project(":core"))
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.8.1")

    implementation(platform("androidx.compose:compose-bom:2025.10.01"))
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.activity:activity-compose:1.11.0")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.9.4")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.9.4")

    implementation("androidx.room:room-runtime:2.8.1")
    implementation("androidx.room:room-ktx:2.8.1")
    ksp("androidx.room:room-compiler:2.8.1")

    implementation("androidx.work:work-runtime-ktx:2.10.5")
    implementation("com.google.android.gms:play-services-mlkit-document-scanner:16.0.0")
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")

    testImplementation(kotlin("test"))
}

tasks.withType<Test> { useJUnitPlatform() }

// The same shape as `GET /companion-app/version`, published next to the APK so the Instance image (#375) and the
// Release can carry it.
val versionMetadata = layout.buildDirectory.file("outputs/companion-app-version.json")
tasks.register("writeVersionMetadata") {
    val json = """{"version_name":"$appVersionName","version_code":$appVersionCode}""" + "\n"
    outputs.file(versionMetadata)
    doLast { versionMetadata.get().asFile.also { it.parentFile.mkdirs() }.writeText(json) }
}

// The keystore is decoded only when a release signing task runs, and removed again once the APK is packaged,
// so it never sits in the build directory between builds.
if (keystoreBase64 != null) {
    val decodeKeystore = tasks.register("decodeReleaseKeystore") {
        outputs.upToDateWhen { false }
        doLast {
            keystoreFile.parentFile.mkdirs()
            keystoreFile.writeBytes(Base64.getMimeDecoder().decode(keystoreBase64))
        }
    }
    val removeKeystore = tasks.register<Delete>("removeReleaseKeystore") { delete(keystoreFile) }
    tasks.configureEach {
        if (name == "validateSigningRelease") dependsOn(decodeKeystore)
        if (name == "packageRelease") finalizedBy(removeKeystore)
    }
}
