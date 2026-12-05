rootProject.name = "tallybadger-capture"

pluginManagement {
    repositories {
        gradlePluginPortal()
        google()
        mavenCentral()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

// The plain-Kotlin core (#370). The Android shell (#371) adds `include(":app")` here.
include(":core")
