<?php
/**
 * Feedback API Endpoint
 *
 * Receives user feedback submissions and stores them in MySQL database.
 *
 * POST /api/feedback.php   (same-origin only)
 * Body: { "message": "User feedback text", "page_url": "optional" }
 *
 * GET /api/feedback.php?check=1
 * Health check: opens the connection a submission uses and reads the table. The
 * site can't tell when this breaks: in 2026 feedback was lost for a month after a
 * database password change.
 *
 * Response: { "success": true } or { "success": false, "error": "..." }
 */

require __DIR__ . '/beacon_lib.php';

const MAX_BODY_BYTES = 65536;
const MAX_MESSAGE_CHARS = 10000;
const GLOBAL_PER_HOUR = 60;
const PER_CLIENT_PER_HOUR = 10;

header('Content-Type: application/json');

function respond($status, $error = null) {
    http_response_code($status);
    echo json_encode($error === null ? ['success' => true] : ['success' => false, 'error' => $error]);
    exit;
}

$isCheck = $_SERVER['REQUEST_METHOD'] === 'GET' && ($_GET['check'] ?? '') === '1';
if (!$isCheck) beacon_require_same_origin_post();

// Load database configuration
$configPath = __DIR__ . '/config.php';
if (!file_exists($configPath)) respond(500, 'Server configuration missing');
require_once $configPath;

if (!$isCheck) {
    $data = beacon_read_json(MAX_BODY_BYTES);
    if (!is_string($data['message'] ?? null)) respond(400, 'Missing message field');
    $message = trim($data['message']);
    if ($message === '') respond(400, 'Message cannot be empty');
    if (mb_strlen($message) > MAX_MESSAGE_CHARS) respond(400, 'Message too long (max 10000 characters)');

    // Get optional metadata
    $userAgent = isset($_SERVER['HTTP_USER_AGENT']) ? mb_substr($_SERVER['HTTP_USER_AGENT'], 0, 500) : null;
    $pageUrl = is_string($data['page_url'] ?? null) ? mb_substr($data['page_url'], 0, 500) : null;

    // If the counter can't be kept, accept the message: losing feedback is worse.
    $limitDir = beacon_data_dir('FOMO_FEEDBACK_DIR', 'feedback');
    $lock = $limitDir !== '' ? beacon_lock($limitDir) : null;
    if ($lock) {
        $allowed = beacon_within_limits($limitDir, 'all', GLOBAL_PER_HOUR, PER_CLIENT_PER_HOUR);
        beacon_unlock($lock);
        if (!$allowed) respond(429, 'Too many messages in the last hour. Please try again later.');
    }
}

try {
    // Connect to database
    $pdo = new PDO(
        "mysql:host=" . DB_HOST . ";dbname=" . DB_NAME . ";charset=utf8mb4",
        DB_USER,
        DB_PASS,
        [
            PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION,
            PDO::ATTR_DEFAULT_FETCH_MODE => PDO::FETCH_ASSOC,
            PDO::ATTR_EMULATE_PREPARES => false
        ]
    );

    if ($isCheck) {
        $pdo->query("SELECT id FROM feedback LIMIT 1");
        respond(200);
    }

    // Insert feedback
    $stmt = $pdo->prepare("
        INSERT INTO feedback (message, user_agent, page_url, created_at)
        VALUES (:message, :user_agent, :page_url, NOW())
    ");

    $stmt->execute([
        ':message' => $message,
        ':user_agent' => $userAgent,
        ':page_url' => $pageUrl
    ]);

    respond(200);

} catch (PDOException $e) {
    // Log error but don't expose details to client
    error_log("Feedback API error: " . $e->getMessage());
    respond(500, 'Database error');
}
