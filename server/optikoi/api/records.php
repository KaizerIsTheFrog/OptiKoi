<?php
// OptiKoi upload API, called by the laptop app (src/cloud_sync.py). Every request needs the X-API-Key header.
//   GET                                  -> {"ok":true,"records":N}  (connection test)
//   POST record=<json> [image] [overlay] -> insert or update one record (matched by uid)
//   POST action=delete uid=<uid>         -> delete one record and its images
declare(strict_types=1);
require __DIR__ . '/../lib.php';

header('Content-Type: application/json; charset=utf-8');
header('Cache-Control: no-store');

function reply(int $code, array $data): void
{
    http_response_code($code);
    echo json_encode($data, JSON_UNESCAPED_SLASHES);
    exit;
}

$apiKey = (string) cfg('api_key', '');
if (strlen($apiKey) < 24 || str_starts_with($apiKey, 'PASTE_')) {
    reply(500, ['error' => 'set a real api_key (24+ characters) in config.php']);
}
if (!hash_equals($apiKey, (string) ($_SERVER['HTTP_X_API_KEY'] ?? ''))) {
    reply(401, ['error' => 'invalid API key']);
}

try {
    $pdo = db();
} catch (Throwable $e) {
    reply(500, ['error' => 'database connection failed: ' . $e->getMessage()]);
}

if ($_SERVER['REQUEST_METHOD'] === 'GET') {
    $n = (int) $pdo->query('SELECT COUNT(*) FROM records')->fetchColumn();
    reply(200, ['ok' => true, 'records' => $n, 'php' => PHP_VERSION]);
}
if ($_SERVER['REQUEST_METHOD'] !== 'POST') {
    reply(405, ['error' => 'use GET or POST']);
}

// ------------------------------------------------------------------ delete
if (($_POST['action'] ?? '') === 'delete') {
    $uid = strtolower((string) ($_POST['uid'] ?? ''));
    if (!preg_match(UID_RE, $uid)) {
        reply(400, ['error' => 'invalid uid']);
    }
    $pdo->prepare('DELETE FROM records WHERE uid = ?')->execute([$uid]);
    foreach (['image', 'overlay'] as $kind) {
        if (is_file(upload_path($uid, $kind))) {
            unlink(upload_path($uid, $kind));
        }
    }
    reply(200, ['ok' => true, 'deleted' => $uid]);
}

// ------------------------------------------------------------------ upsert
$rec = json_decode((string) ($_POST['record'] ?? ''), true);
if (!is_array($rec)) {
    reply(400, ['error' => 'missing or invalid "record" JSON']);
}
$uid = strtolower((string) ($rec['uid'] ?? ''));
if (!preg_match(UID_RE, $uid)) {
    reply(400, ['error' => 'invalid uid']);
}
$device = (string) ($rec['device_id'] ?? '');
if (!preg_match('/^[A-Za-z0-9_.-]{1,64}$/', $device)) {
    reply(400, ['error' => 'invalid device_id']);
}
$ts = (string) ($rec['captured_at'] ?? '');
$captured = preg_match('/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}$/', $ts) ? str_replace('T', ' ', $ts) : null;

$str = fn(string $k, int $n): ?string => isset($rec[$k]) && is_scalar($rec[$k]) ? cut((string) $rec[$k], $n) : null;
$num = fn(string $k): ?float => isset($rec[$k]) && is_numeric($rec[$k]) ? (float) $rec[$k] : null;

function save_image(string $field, string $dest): bool
{
    $f = $_FILES[$field] ?? null;
    if ($f === null || $f['error'] === UPLOAD_ERR_NO_FILE) {
        return false;
    }
    if ($f['error'] !== UPLOAD_ERR_OK) {
        reply(400, ['error' => "$field upload failed (PHP upload error {$f['error']})"]);
    }
    if ($f['size'] > (float) cfg('max_upload_mb', 8) * 1024 * 1024) {
        reply(413, ['error' => "$field is too large"]);
    }
    $info = @getimagesize($f['tmp_name']);
    if ($info === false || $info[2] !== IMAGETYPE_JPEG) {
        reply(400, ['error' => "$field must be a JPEG image"]);
    }
    if (!is_dir(UPLOAD_DIR) && !mkdir(UPLOAD_DIR, 0755, true)) {
        reply(500, ['error' => 'cannot create the uploads folder']);
    }
    if (!move_uploaded_file($f['tmp_name'], $dest)) {
        reply(500, ['error' => "could not store $field (check uploads folder permissions)"]);
    }
    return true;
}

$hasImage = save_image('image', upload_path($uid, 'image'));
$hasOverlay = save_image('overlay', upload_path($uid, 'overlay'));

$detail = isset($rec['detail']) ? json_encode($rec['detail'], JSON_UNESCAPED_SLASHES) : null;
$row = [
    'uid' => $uid,
    'device_id' => $device,
    'local_id' => isset($rec['local_id']) && is_numeric($rec['local_id']) ? (int) $rec['local_id'] : null,
    'captured_at' => $captured,
    'source' => $str('source', 16),
    'pred_variety' => $str('pred_variety', 32),
    'variety_conf' => $num('variety_conf'),
    'pred_grade' => $str('pred_grade', 16),
    'final_variety' => $str('final_variety', 32),
    'final_grade' => $str('final_grade', 16),
    'overridden' => empty($rec['overridden']) ? 0 : 1,
    'ovr_note' => $str('ovr_note', 500),
    'total' => $num('total'),
    'pattern' => $num('pattern'),
    'proportion' => $num('proportion'),
    'ratio' => $num('ratio'),
    'issues' => $str('issues', 2000),
    'cull_rules' => $str('cull_rules', 2000),
    'detail' => $detail,
    'has_image' => $hasImage ? 1 : 0,
    'has_overlay' => $hasOverlay ? 1 : 0,
];

$mysql = is_mysql($pdo);
$cols = array_keys($row);
$set = [];
foreach ($cols as $c) {
    if ($c === 'uid') {
        continue;
    }
    if ($c === 'has_image' || $c === 'has_overlay') {   // keep 1 once an image has been stored
        $set[] = $mysql ? "$c = GREATEST($c, VALUES($c))" : "$c = MAX($c, excluded.$c)";
    } else {
        $set[] = $mysql ? "$c = VALUES($c)" : "$c = excluded.$c";
    }
}
$set[] = 'updated_at = CURRENT_TIMESTAMP';
$sql = 'INSERT INTO records (' . implode(', ', $cols) . ') VALUES (:' . implode(', :', $cols) . ') '
    . ($mysql ? 'ON DUPLICATE KEY UPDATE ' : 'ON CONFLICT(uid) DO UPDATE SET ') . implode(', ', $set);
$pdo->prepare($sql)->execute($row);

reply(200, ['ok' => true, 'uid' => $uid]);
