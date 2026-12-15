<?php
// Copy this file to config.php (same folder) and fill in your values.
// config.php holds passwords: never commit it to GitHub (it is in .gitignore) and never share it.
return [
    // cPanel -> MySQL Databases. cPanel adds your account name in front, e.g. "abcd1234_optikoi".
    'dsn'     => 'mysql:host=localhost;dbname=CPANELUSER_optikoi;charset=utf8mb4',
    'db_user' => 'CPANELUSER_optikoi',
    'db_pass' => 'PASTE_THE_DATABASE_USER_PASSWORD',

    // Long random secret shared with the laptop (src/cloud.yaml -> api_key). At least 24 characters.
    // Generate one with:  python -c "import secrets; print(secrets.token_urlsafe(32))"
    'api_key' => 'PASTE_A_LONG_RANDOM_KEY',

    // Password for the record viewer page (https://youcanyouup.com.my/optikoi/).
    'view_password' => 'CHOOSE_A_VIEWER_PASSWORD',

    'max_upload_mb' => 8,
];
