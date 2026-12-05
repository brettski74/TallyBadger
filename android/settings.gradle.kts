rootProject.name = "tallybadger-companion"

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

// The plain-Kotlin core (#370) and the Android shell around it (#371).
include(":core")
include(":app")
