plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// La interfaz es la misma que la de la app de Linux: se copia de linux/maggar/web al compilar.
val copyWeb by tasks.registering(Copy::class) {
    from(rootProject.file("../linux/maggar/web"))
    into(layout.projectDirectory.dir("src/main/assets/web"))
}

android {
    namespace = "io.maggar.app"
    compileSdk = 35

    defaultConfig {
        applicationId = "io.maggar.app"
        minSdk = 24
        targetSdk = 35
        versionCode = 2
        versionName = "0.2.0"
    }

    signingConfigs {
        // Firma: si hay una clave privada en las variables de entorno (secretos de GitHub), se usa;
        // si no, la clave de pruebas del repositorio (debug.keystore, contraseña «android»).
        create("maggar") {
            val ks = System.getenv("MAGGAR_KEYSTORE")
            if (ks != null && file(ks).exists()) {
                storeFile = file(ks)
                storePassword = System.getenv("MAGGAR_KEYSTORE_PASSWORD")
                keyAlias = System.getenv("MAGGAR_KEY_ALIAS")
                keyPassword = System.getenv("MAGGAR_KEY_PASSWORD")
            } else {
                storeFile = file("debug.keystore")
                storePassword = "android"
                keyAlias = "androiddebugkey"
                keyPassword = "android"
            }
        }
    }

    buildTypes {
        getByName("debug") {
            signingConfig = signingConfigs.getByName("maggar")
        }
        getByName("release") {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("maggar")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    testOptions {
        unitTests.isReturnDefaultValues = true
    }
}

tasks.named("preBuild") { dependsOn(copyWeb) }

dependencies {
    implementation("androidx.webkit:webkit:1.13.0")
    implementation("com.google.android.gms:play-services-nearby:19.3.0")
    testImplementation("junit:junit:4.13.2")
}
