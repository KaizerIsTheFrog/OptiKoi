<?php
// Serves a stored fish photo (kind=image) or analysis image (kind=overlay) to a logged-in viewer.
declare(strict_types=1);
require __DIR__ . '/lib.php';

start_session();
$ok = logged_in();
session_write_close();   // do not hold the session lock while sending the image
if (!$ok) {
    http_response_code(403);
    exit;
}
$uid = strtolower((string) ($_GET['uid'] ?? ''));
$kind = (string) ($_GET['kind'] ?? 'image');
if (!preg_match(UID_RE, $uid) || !in_array($kind, ['image', 'overlay'], true) || !is_file(upload_path($uid, $kind))) {
    http_response_code(404);
    exit;
}
header('Content-Type: image/jpeg');
header('Cache-Control: private, max-age=86400');
header('X-Content-Type-Options: nosniff');
readfile(upload_path($uid, $kind));
