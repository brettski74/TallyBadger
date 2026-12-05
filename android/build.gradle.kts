// Plugin versions live here so the Android shell module (#371) shares them.
plugins {
    kotlin("jvm") version "2.1.21" apply false
    kotlin("plugin.serialization") version "2.1.21" apply false
    kotlin("plugin.compose") version "2.1.21" apply false
    kotlin("android") version "2.1.21" apply false
    id("com.android.application") version "8.13.2" apply false
    id("com.google.devtools.ksp") version "2.1.21-2.0.2" apply false
}
