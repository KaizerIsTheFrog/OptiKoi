<?php
// Shared code for the OptiKoi record server. Not meant to be opened in a browser (.htaccess blocks it).
declare(strict_types=1);

$cfgFile = __DIR__ . '/config.php';
if (!is_file($cfgFile)) {
    http_response_code(500);
    exit('OptiKoi: config.php is missing. Copy config.sample.php to config.php and fill it in.');
}
$GLOBALS['OPTIKOI_CFG'] = require $cfgFile;

const UPLOAD_DIR = __DIR__ . '/uploads';
const UID_RE = '/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/';

function cfg(string $key, $default = null)
{
    return $GLOBALS['OPTIKOI_CFG'][$key] ?? $default;
}

function db(): PDO
{
    static $pdo = null;
    if ($pdo === null) {
        $pdo = new PDO((string) cfg('dsn'), (string) cfg('db_user', ''), (string) cfg('db_pass', ''), [
            PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
        ]);
        ensure_schema($pdo);
    }
    return $pdo;
}

function is_mysql(PDO $pdo): bool
{
    return $pdo->getAttribute(PDO::ATTR_DRIVER_NAME) === 'mysql';
}

/** Creates the table on first use, so no SQL import is needed. MySQL/MariaDB on the host; SQLite for local tests. */
function ensure_schema(PDO $pdo): void
{
    if (is_mysql($pdo)) {
        $pdo->exec("CREATE TABLE IF NOT EXISTS records (
            id INT UNSIGNED AUTO_INCREMENT PRIMARY KEY,
            uid CHAR(36) NOT NULL,
            device_id VARCHAR(64) NOT NULL,
            local_id INT UNSIGNED NULL,
            captured_at DATETIME NULL,
            source VARCHAR(16) NULL,
            pred_variety VARCHAR(32) NULL,
            variety_conf DOUBLE NULL,
            pred_grade VARCHAR(16) NULL,
            final_variety VARCHAR(32) NULL,
            final_grade VARCHAR(16) NULL,
            overridden TINYINT(1) NOT NULL DEFAULT 0,
            ovr_note VARCHAR(500) NULL,
            total DOUBLE NULL,
            pattern DOUBLE NULL,
            proportion DOUBLE NULL,
            ratio DOUBLE NULL,
            issues TEXT NULL,
            cull_rules TEXT NULL,
            detail MEDIUMTEXT NULL,
            has_image TINYINT(1) NOT NULL DEFAULT 0,
            has_overlay TINYINT(1) NOT NULL DEFAULT 0,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE KEY uq_uid (uid),
            KEY idx_grade (final_grade),
            KEY idx_variety (final_variety),
            KEY idx_captured (captured_at)
        ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4");
    } else {
        $pdo->exec("CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid TEXT NOT NULL UNIQUE,
            device_id TEXT NOT NULL,
            local_id INTEGER, captured_at TEXT, source TEXT,
            pred_variety TEXT, variety_conf REAL, pred_grade TEXT,
            final_variety TEXT, final_grade TEXT,
            overridden INTEGER NOT NULL DEFAULT 0, ovr_note TEXT,
            total REAL, pattern REAL, proportion REAL, ratio REAL,
            issues TEXT, cull_rules TEXT, detail TEXT,
            has_image INTEGER NOT NULL DEFAULT 0, has_overlay INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)");
    }
}

function upload_path(string $uid, string $kind): string
{
    return UPLOAD_DIR . '/' . $uid . ($kind === 'overlay' ? '_overlay' : '') . '.jpg';
}

function h($s): string
{
    return htmlspecialchars((string) ($s ?? ''), ENT_QUOTES, 'UTF-8');
}

function cut(?string $s, int $n): ?string
{
    if ($s === null || $s === '') {
        return null;
    }
    return function_exists('mb_substr') ? mb_substr($s, 0, $n) : substr($s, 0, $n);
}

function start_session(): void
{
    $https = !empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off';
    session_name('optikoi');
    session_set_cookie_params(['httponly' => true, 'samesite' => 'Lax', 'secure' => $https]);
    session_start();
}

function logged_in(): bool
{
    return !empty($_SESSION['optikoi_ok']);
}
