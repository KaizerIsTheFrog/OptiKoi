<?php
// OptiKoi record viewer: https://youcanyouup.com.my/optikoi/   (password = view_password in config.php)
declare(strict_types=1);
require __DIR__ . '/lib.php';

start_session();

if (isset($_GET['logout'])) {
    $_SESSION = [];
    session_destroy();
    header('Location: ./');
    exit;
}

$loginError = '';
if ($_SERVER['REQUEST_METHOD'] === 'POST' && isset($_POST['password'])) {
    $pw = (string) cfg('view_password', '');
    if ($pw !== '' && !str_starts_with($pw, 'CHOOSE_') && hash_equals($pw, (string) $_POST['password'])) {
        session_regenerate_id(true);
        $_SESSION['optikoi_ok'] = true;
        header('Location: ./');
        exit;
    }
    sleep(1);  // slow down password guessing
    $loginError = 'Wrong password.';
}

function nice(?string $v): string
{
    return $v === null ? '-' : preg_replace('/(?<=[a-z])(?=[A-Z])/', ' ', $v);
}

function page_head(string $title): void
{
    echo '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        . '<meta name="viewport" content="width=device-width, initial-scale=1">'
        . '<title>' . h($title) . '</title><style>
:root{--accent:#c8102e;--line:#e2e6ee;--muted:#6b7486;--A:#1f9d55;--B:#d98b00;--Cull:#c62828;--other:#6b7486}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 "Segoe UI",system-ui,sans-serif;background:#f3f5f8;color:#1d2433}
header{display:flex;align-items:center;gap:14px;padding:12px 24px;background:#fff;border-bottom:3px solid var(--accent)}
h1{margin:0;font-size:22px;color:var(--accent)}header .sub{color:var(--muted)}header a{margin-left:auto;color:var(--muted)}
main{padding:16px 24px}.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:16px;margin-bottom:16px}
.stats{display:flex;flex-wrap:wrap;gap:10px}.stat{border:1px solid var(--line);border-radius:8px;padding:8px 14px;min-width:110px}
.stat b{display:block;font-size:22px}.stat span{color:var(--muted);font-size:12px}
form.filters{display:flex;flex-wrap:wrap;gap:10px;align-items:end}label{display:flex;flex-direction:column;font-size:12px;color:var(--muted);gap:3px}
select,input{font:inherit;padding:6px 8px;border:1px solid var(--line);border-radius:6px}
button,.btn{font:inherit;padding:7px 14px;border-radius:6px;border:1px solid var(--line);background:#fff;cursor:pointer;color:inherit;text-decoration:none}
button.primary{background:var(--accent);border-color:var(--accent);color:#fff}
table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
th{font-size:12px;color:var(--muted)}.thumb{width:72px;height:46px;object-fit:cover;border-radius:4px;display:block;background:#111}
.tag{display:inline-block;padding:1px 9px;border-radius:99px;font-size:12px;font-weight:600;color:#fff;background:var(--other)}
.g-A{background:var(--A)}.g-B{background:var(--B)}.g-Cull{background:var(--Cull)}
.small{font-size:12px;color:var(--muted)}s{color:var(--muted);font-size:12px}.wrap{overflow-x:auto}
.pager{display:flex;gap:8px;align-items:center;margin-top:12px}
.login{max-width:340px;margin:12vh auto}.login input{width:100%;margin:8px 0 12px}.err{color:var(--Cull)}
</style></head><body>';
}

// -------------------------------------------------------------------- login page
if (!logged_in()) {
    page_head('OptiKoi - sign in');
    echo '<div class="card login"><h1>OptiKoi</h1><p class="small">Koi selection records</p>'
        . '<form method="post"><label>Password<input type="password" name="password" autofocus required></label>'
        . ($loginError ? '<p class="err">' . h($loginError) . '</p>' : '')
        . '<button class="primary" type="submit">Sign in</button></form></div></body></html>';
    exit;
}

// -------------------------------------------------------------------- data
try {
    $pdo = db();
} catch (Throwable $e) {
    http_response_code(500);
    page_head('OptiKoi - error');
    echo '<main><div class="card err">Database connection failed. Check dsn, db_user and db_pass in config.php.</div></main>';
    exit;
}

$variety = (string) ($_GET['variety'] ?? '');
$grade = (string) ($_GET['grade'] ?? '');
$device = (string) ($_GET['device'] ?? '');
$where = [];
$params = [];
if ($variety !== '') { $where[] = 'final_variety = ?'; $params[] = $variety; }
if ($grade !== '')   { $where[] = 'final_grade = ?';   $params[] = $grade; }
if ($device !== '')  { $where[] = 'device_id = ?';     $params[] = $device; }
$whereSql = $where ? ' WHERE ' . implode(' AND ', $where) : '';

$cols = 'uid, device_id, local_id, captured_at, source, pred_variety, variety_conf, pred_grade, final_variety, '
    . 'final_grade, overridden, ovr_note, total, pattern, proportion, ratio, issues, cull_rules, has_image, has_overlay';

// CSV export of the filtered records
if (($_GET['export'] ?? '') === 'csv') {
    $st = $pdo->prepare("SELECT $cols FROM records$whereSql ORDER BY captured_at, id");
    $st->execute($params);
    header('Content-Type: text/csv; charset=utf-8');
    header('Content-Disposition: attachment; filename="optikoi_records.csv"');
    $out = fopen('php://output', 'w');
    $first = true;
    while ($r = $st->fetch()) {
        unset($r['has_image'], $r['has_overlay']);
        if ($first) { fputcsv($out, array_keys($r), ',', '"', ''); $first = false; }
        fputcsv($out, $r, ',', '"', '');
    }
    exit;
}

$per = 50;
$pageNo = max(1, (int) ($_GET['page'] ?? 1));
$st = $pdo->prepare("SELECT COUNT(*) FROM records$whereSql");
$st->execute($params);
$count = (int) $st->fetchColumn();
$pages = max(1, (int) ceil($count / $per));
$pageNo = min($pageNo, $pages);
$st = $pdo->prepare("SELECT $cols FROM records$whereSql ORDER BY captured_at DESC, id DESC LIMIT $per OFFSET " . (($pageNo - 1) * $per));
$st->execute($params);
$rows = $st->fetchAll();

$byGrade = ['A' => 0, 'B' => 0, 'Cull' => 0, 'RECAPTURE' => 0];
foreach ($pdo->query('SELECT final_grade g, COUNT(*) n FROM records GROUP BY final_grade') as $r) {
    $byGrade[$r['g'] ?? 'RECAPTURE'] = ($byGrade[$r['g'] ?? 'RECAPTURE'] ?? 0) + (int) $r['n'];
}
$total = array_sum($byGrade);
$overridden = (int) $pdo->query('SELECT COUNT(*) FROM records WHERE overridden = 1')->fetchColumn();
$varieties = $pdo->query('SELECT DISTINCT final_variety FROM records WHERE final_variety IS NOT NULL ORDER BY 1')->fetchAll(PDO::FETCH_COLUMN);
$devices = $pdo->query('SELECT DISTINCT device_id FROM records ORDER BY 1')->fetchAll(PDO::FETCH_COLUMN);

function options(array $values, string $selected, string $all): string
{
    $html = '<option value="">' . h($all) . '</option>';
    foreach ($values as $v) {
        $html .= '<option value="' . h($v) . '"' . ($v === $selected ? ' selected' : '') . '>' . h(nice($v)) . '</option>';
    }
    return $html;
}

function link_with(array $extra): string
{
    $q = array_filter(array_merge(['variety' => $_GET['variety'] ?? '', 'grade' => $_GET['grade'] ?? '',
        'device' => $_GET['device'] ?? ''], $extra), fn($v) => $v !== '' && $v !== null);
    return '?' . http_build_query($q);
}

// -------------------------------------------------------------------- page
page_head('OptiKoi records');
echo '<header><h1>OptiKoi</h1><span class="sub">Koi selection records</span><a href="?logout=1">Sign out</a></header><main>';

echo '<div class="card stats">';
echo '<div class="stat"><b>' . $total . '</b><span>fish recorded</span></div>';
foreach (['A' => 'Grade A', 'B' => 'Grade B', 'Cull' => 'Cull', 'RECAPTURE' => 'Re-capture'] as $g => $label) {
    echo '<div class="stat"><b>' . ($byGrade[$g] ?? 0) . '</b><span>' . h($label) . '</span></div>';
}
echo '<div class="stat"><b>' . $overridden . '</b><span>manually overridden</span></div></div>';

echo '<div class="card"><form class="filters" method="get">'
    . '<label>Variety<select name="variety">' . options($varieties, $variety, 'All varieties') . '</select></label>'
    . '<label>Grade<select name="grade">' . options(['A', 'B', 'Cull', 'RECAPTURE'], $grade, 'All grades') . '</select></label>'
    . '<label>Device<select name="device">' . options($devices, $device, 'All devices') . '</select></label>'
    . '<button class="primary" type="submit">Filter</button><a class="btn" href="./">Clear</a>'
    . '<a class="btn" href="' . h(link_with(['export' => 'csv'])) . '">Export CSV</a></form></div>';

echo '<div class="card"><div class="small">' . $count . ' matching record(s)</div><div class="wrap"><table><thead><tr>'
    . '<th></th><th>Captured</th><th>Device</th><th>Variety</th><th>Grade</th><th>Score</th><th>Head : length</th>'
    . '<th>Notes</th></tr></thead><tbody>';
if (!$rows) {
    echo '<tr><td colspan="8" class="small">No records yet.</td></tr>';
}
foreach ($rows as $r) {
    $uid = h($r['uid']);
    $thumb = $r['has_image']
        ? '<a href="img.php?kind=' . ($r['has_overlay'] ? 'overlay' : 'image') . '&amp;uid=' . $uid . '" target="_blank" title="Open analysis image">'
          . '<img class="thumb" loading="lazy" alt="" src="img.php?kind=image&amp;uid=' . $uid . '"></a>'
        : '';
    $var = h(nice($r['final_variety']));
    if ($r['overridden'] && $r['pred_variety'] !== $r['final_variety']) {
        $var .= ' <s>' . h(nice($r['pred_variety'])) . '</s>';
    }
    $g = (string) $r['final_grade'];
    $gradeHtml = '<span class="tag g-' . h($g) . '">' . h($g === 'RECAPTURE' ? 'Re-capture' : $g) . '</span>';
    if ($r['overridden'] && $r['pred_grade'] !== $r['final_grade']) {
        $gradeHtml .= ' <s>' . h($r['pred_grade']) . '</s>';
    }
    $notes = [];
    if ($r['overridden']) { $notes[] = '&#9998; ' . h($r['ovr_note'] ?: 'manual override'); }
    if ($r['cull_rules']) { $notes[] = h($r['cull_rules']); }
    if ($r['issues'])     { $notes[] = h($r['issues']); }
    echo '<tr><td>' . $thumb . '</td>'
        . '<td>' . h($r['captured_at']) . '<div class="small">#' . h($r['local_id']) . ' ' . h($r['source']) . '</div></td>'
        . '<td>' . h($r['device_id']) . '</td>'
        . '<td>' . $var . ($r['variety_conf'] !== null ? '<div class="small">' . round((float) $r['variety_conf'] * 100) . '% confidence</div>' : '') . '</td>'
        . '<td>' . $gradeHtml . '</td>'
        . '<td>' . ($r['total'] !== null ? number_format((float) $r['total'], 2) : '-') . '</td>'
        . '<td>' . ($r['ratio'] !== null ? '1 : ' . number_format((float) $r['ratio'], 2) : '-') . '</td>'
        . '<td class="small">' . implode('<br>', $notes) . '</td></tr>';
}
echo '</tbody></table></div>';
if ($pages > 1) {
    echo '<div class="pager">';
    if ($pageNo > 1) { echo '<a class="btn" href="' . h(link_with(['page' => $pageNo - 1])) . '">&larr; Newer</a>'; }
    echo '<span class="small">Page ' . $pageNo . ' of ' . $pages . '</span>';
    if ($pageNo < $pages) { echo '<a class="btn" href="' . h(link_with(['page' => $pageNo + 1])) . '">Older &rarr;</a>'; }
    echo '</div>';
}
echo '</div></main></body></html>';
