<?php
// php-native target: php-src's own rfc1867 multipart parser.
//
// The single most valuable target on the fleet. PHP parses multipart bodies in
// C, inside the SAPI, before any user code runs -- so $_POST and $_FILES are
// already populated on entry and there is no error to catch. Its behaviour on
// malformed input is therefore unlike every other target here: it does not
// reject, it silently produces whatever its state machine made of the bytes.
//
// Note the consequence for the oracle: php-native rarely reports parse_error.
// A split where every other target says reject_app and PHP says accept_canary
// is the expected shape of a PHP finding, not an anomaly.

declare(strict_types=1);

const TARGET = 'php-native';
const MAX_VALUE = 4096;

function mk_field($name, $value, string $kind = 'text', $filename = null): array
{
    $text = (string) $value;
    return [
        'name' => (string) $name,
        'value' => substr($text, 0, MAX_VALUE),
        'kind' => $kind,
        'filename' => $filename === null ? null : (string) $filename,
        'value_truncated' => strlen($text) > MAX_VALUE,
    ];
}

$fields = [];
$parse_error = null;

// php://input is empty for multipart/form-data (the SAPI consumed it), so the
// body length has to come from the header for that case.
$raw = @file_get_contents('php://input');
$body_len = $raw === false ? 0 : strlen($raw);
$content_type = $_SERVER['CONTENT_TYPE'] ?? null;

if ($body_len === 0 && isset($_SERVER['CONTENT_LENGTH'])) {
    $body_len = (int) $_SERVER['CONTENT_LENGTH'];
}

if (stripos((string) $content_type, 'multipart/') !== false) {
    // $_POST preserves the order the C parser emitted parts in.
    foreach ($_POST as $name => $value) {
        if (is_array($value)) {
            foreach ($value as $v) {
                $fields[] = mk_field($name, is_array($v) ? json_encode($v) : $v, 'text');
            }
        } else {
            $fields[] = mk_field($name, $value, 'text');
        }
    }
    foreach ($_FILES as $name => $info) {
        $content = '';
        if (isset($info['tmp_name']) && is_string($info['tmp_name']) && is_readable($info['tmp_name'])) {
            $content = (string) @file_get_contents($info['tmp_name']);
        }
        $fields[] = mk_field($name, $content, 'file', $info['name'] ?? null);
        // Surface the SAPI's own upload error code -- the closest thing PHP
        // has to a parse error.
        if (isset($info['error']) && (int) $info['error'] !== UPLOAD_ERR_OK && $parse_error === null) {
            $parse_error = 'upload error code ' . (int) $info['error'];
        }
    }
} elseif (stripos((string) $content_type, 'urlencoded') !== false) {
    // parse_str() is what PHP applies to the body; it mangles names (dots and
    // spaces become underscores), which is itself a reportable behaviour.
    $parsed = [];
    parse_str((string) $raw, $parsed);
    foreach ($parsed as $name => $value) {
        $fields[] = mk_field($name, is_array($value) ? json_encode($value) : $value, 'text');
    }
} elseif (stripos((string) $content_type, 'json') !== false) {
    $decoded = json_decode((string) $raw, true);
    if (json_last_error() !== JSON_ERROR_NONE) {
        $parse_error = 'json_decode: ' . json_last_error_msg();
    } elseif (is_array($decoded)) {
        foreach ($decoded as $name => $value) {
            $fields[] = mk_field($name, is_array($value) ? json_encode($value) : $value, 'text');
        }
    }
}

$doc = [
    'target' => TARGET,
    'lang' => 'php',
    'framework' => 'php-builtin',
    'framework_version' => PHP_VERSION,
    'parser' => 'php-src-rfc1867',
    'request_id' => (string) ($_SERVER['HTTP_X_CHIMERA_ID'] ?? ''),
    'method' => (string) ($_SERVER['REQUEST_METHOD'] ?? ''),
    'path' => (string) (parse_url($_SERVER['REQUEST_URI'] ?? '', PHP_URL_PATH) ?? ''),
    'content_type' => $content_type,
    'body_len' => $body_len,
    'fields' => $fields,
    'parse_error' => $parse_error,
];

http_response_code(200);
header('Content-Type: application/json');
echo json_encode($doc, JSON_UNESCAPED_SLASHES | JSON_INVALID_UTF8_SUBSTITUTE);
