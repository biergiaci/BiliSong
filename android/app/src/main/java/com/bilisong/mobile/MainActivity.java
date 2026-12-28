package com.bilisong.mobile;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Bitmap;
import android.graphics.Color;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.Message;
import android.text.InputType;
import android.view.Menu;
import android.view.MenuItem;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.TextView;
import android.widget.Toast;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

import java.io.File;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * 手机端主界面：在应用进程内启动 Python 本地服务，随后在 WebView 中运行手机版页面。
 * 不再需要电脑端配对、局域网或访问码。
 */
public class MainActivity extends Activity {
    private static final int MENU_REFRESH = 1;
    private static final int MENU_ABOUT = 3;
    static final String VERSION = "2.2.0";

    private final ExecutorService executor = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());

    private WebView webView;
    private View offlineOverlay;
    private TextView offlineTitle;
    private TextView offlineText;
    private boolean pageLoaded = false;
    private boolean mainFrameError = false;
    private String pendingShare;
    private int shareRetries = 0;
    private long lastBackPressed = 0;
    private long lastResumeAt = 0;
    private boolean destroyed = false;
    private int serverPort = 8765;
    private String serverUrl;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);
        webView = findViewById(R.id.webView);
        offlineOverlay = findViewById(R.id.offlineOverlay);
        offlineTitle = findViewById(R.id.offlineTitle);
        offlineText = findViewById(R.id.offlineText);
        if (savedInstanceState == null) {
            pendingShare = extractShareText(getIntent());
        }
        configureWebView();
        findViewById(R.id.retryBtn).setOnClickListener(v -> retryOrReload());
        findViewById(R.id.repairBtn).setOnClickListener(v -> openInBrowser());
        setTitle("B站听歌");
        invalidateOptionsMenu();
        try {
            if (!Python.isStarted()) {
                Python.start(new AndroidPlatform(getApplicationContext()));
            }
        } catch (Throwable e) {
            showOffline("本地服务启动失败", "无法初始化手机本地运行环境：" + describeError(e));
            return;
        }
        startLocalServer();
    }

    private String extractShareText(Intent intent) {
        if (intent == null || !Intent.ACTION_SEND.equals(intent.getAction())) return null;
        String type = intent.getType();
        if (type != null && !type.startsWith("text/")) return null;
        CharSequence text = intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if (text == null) return null;
        String value = text.toString().trim();
        return value.isEmpty() ? null : value;
    }

    private String describeError(Throwable e) {
        String message = e.getMessage();
        if (message == null || message.trim().isEmpty()) message = e.getClass().getSimpleName();
        return message;
    }

    // ------------------------------------------------------------------
    // 本地 Python 服务
    // ------------------------------------------------------------------

    private void startLocalServer() {
        showOffline("正在启动本地服务", "正在准备手机本地服务，请稍候…");
        executor.execute(() -> {
            try {
                File dataDir = new File(getFilesDir(), "data");
                if (!dataDir.exists()) dataDir.mkdirs();
                PyObject result = Python.getInstance().getModule("bilisong_server").callAttr("start", dataDir.getAbsolutePath());
                final String port = result == null ? "" : result.toString();
                if (port.isEmpty()) throw new RuntimeException("未返回服务端口");
                if (destroyed) return;
                ui.post(() -> {
                    if (destroyed) return;
                    try {
                        serverPort = Integer.parseInt(port);
                    } catch (NumberFormatException e) {
                        showOffline("本地服务启动失败", "本地服务返回了无效端口：" + port);
                        return;
                    }
                    serverUrl = "http://127.0.0.1:" + serverPort + "/m";
                    waitForServer(0);
                });
            } catch (Throwable e) {
                if (destroyed) return;
                ui.post(() -> showOffline("本地服务启动失败", "手机本地服务启动失败：" + describeError(e) + "\n\n请点「重试」，或查看系统日志。"));
            }
        });
    }

    private void waitForServer(final int attempt) {
        executor.execute(() -> {
            boolean ready = false;
            HttpURLConnection connection = null;
            try {
                URL url = new URL("http://127.0.0.1:" + serverPort + "/api/health");
                connection = (HttpURLConnection) url.openConnection();
                connection.setConnectTimeout(1500);
                connection.setReadTimeout(1500);
                connection.setRequestMethod("GET");
                int code = connection.getResponseCode();
                ready = code >= 200 && code < 300;
            } catch (Exception ignored) {
            } finally {
                if (connection != null) connection.disconnect();
            }
            final boolean ok = ready;
            ui.post(() -> {
                if (destroyed) return;
                if (ok) {
                    if (offlineOverlay != null) offlineOverlay.setVisibility(View.GONE);
                    webView.setVisibility(View.VISIBLE);
                    pageLoaded = false;
                    mainFrameError = false;
                    webView.loadUrl(serverUrl);
                } else if (attempt < 80) {
                    ui.postDelayed(() -> waitForServer(attempt + 1), 400);
                } else {
                    showOffline("本地服务启动失败", "本地服务没有在预期时间内响应，请点「重试」重新启动。");
                }
            });
        });
    }

    private void retryOrReload() {
        if (serverUrl == null) {
            startLocalServer();
            return;
        }
        showOffline("正在连接本地服务", "正在重新连接手机本地服务…");
        waitForServer(0);
    }

    private void openInBrowser() {
        if (serverUrl == null) {
            Toast.makeText(this, "本地服务还没有准备好", Toast.LENGTH_SHORT).show();
            return;
        }
        openExternal(Uri.parse(serverUrl));
    }

    private void showOffline(String title, String text) {
        if (offlineTitle != null) offlineTitle.setText(title);
        if (offlineText != null) offlineText.setText(text);
        if (offlineOverlay != null) offlineOverlay.setVisibility(View.VISIBLE);
        if (webView != null) webView.setVisibility(View.INVISIBLE);
    }

    // ------------------------------------------------------------------
    // 手机版页面
    // ------------------------------------------------------------------

    private void configureWebView() {
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setSupportMultipleWindows(true);
        settings.setJavaScriptCanOpenWindowsAutomatically(true);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        settings.setLoadWithOverviewMode(true);
        settings.setUseWideViewPort(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setUserAgentString(settings.getUserAgentString() + " BiliSongAndroid/" + VERSION);
        CookieManager cookies = CookieManager.getInstance();
        cookies.setAcceptCookie(true);
        cookies.setAcceptThirdPartyCookies(webView, false);
        webView.setBackgroundColor(Color.parseColor("#0B0D17"));
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        webView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return openIfExternal(request.getUrl());
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                return openIfExternal(Uri.parse(url));
            }

            @Override
            public void onPageStarted(WebView view, String url, Bitmap favicon) {
                pageLoaded = false;
                mainFrameError = false;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                if (mainFrameError) {
                    pageLoaded = false;
                    return;
                }
                pageLoaded = true;
                if (offlineOverlay != null) offlineOverlay.setVisibility(View.GONE);
                webView.setVisibility(View.VISIBLE);
                if (pendingShare != null) {
                    shareRetries = 0;
                    ui.postDelayed(MainActivity.this::flushShare, 350);
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request, WebResourceError error) {
                if (request.isForMainFrame()) {
                    mainFrameError = true;
                    pageLoaded = false;
                    showOffline("页面加载失败", "手机本地服务已启动，但页面加载失败。请点「重试」重新加载。");
                }
            }
        });
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onCreateWindow(WebView view, boolean isDialog, boolean isUserGesture, Message resultMsg) {
                WebView popup = new WebView(MainActivity.this);
                popup.setWebViewClient(new WebViewClient() {
                    @Override
                    public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest request) {
                        openExternal(request.getUrl());
                        return true;
                    }
                });
                WebView.WebViewTransport transport = (WebView.WebViewTransport) resultMsg.obj;
                transport.setWebView(popup);
                resultMsg.sendToTarget();
                return true;
            }

            @Override
            public boolean onJsAlert(WebView view, String url, String message, final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("B站听歌")
                        .setMessage(message)
                        .setPositiveButton("确定", (dialog, which) -> result.confirm())
                        .setOnCancelListener(dialog -> result.cancel())
                        .show();
                return true;
            }

            @Override
            public boolean onJsConfirm(WebView view, String url, String message, final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle("B站听歌")
                        .setMessage(message)
                        .setPositiveButton("确定", (dialog, which) -> result.confirm())
                        .setNegativeButton("取消", (dialog, which) -> result.cancel())
                        .setOnCancelListener(dialog -> result.cancel())
                        .show();
                return true;
            }

            @Override
            public boolean onJsPrompt(WebView view, String url, String message, String defaultValue, final JsPromptResult result) {
                final EditText input = new EditText(MainActivity.this);
                input.setSingleLine(true);
                input.setTextSize(15f);
                input.setTextColor(getColor(R.color.brand_text));
                input.setText(defaultValue == null ? "" : defaultValue);
                input.setSelectAllOnFocus(true);
                input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
                int pad = Math.round(20f * getResources().getDisplayMetrics().density);
                FrameLayout wrap = new FrameLayout(MainActivity.this);
                wrap.setPadding(pad, pad / 2, pad, 0);
                wrap.addView(input);
                new AlertDialog.Builder(MainActivity.this)
                        .setTitle(message)
                        .setView(wrap)
                        .setPositiveButton("确定", (dialog, which) -> result.confirm(input.getText().toString()))
                        .setNegativeButton("取消", (dialog, which) -> result.cancel())
                        .setOnCancelListener(dialog -> result.cancel())
                        .show();
                return true;
            }
        });
    }

    private boolean openIfExternal(Uri uri) {
        if (uri == null) return false;
        if (serverUrl != null) {
            try {
                if (sameOrigin(uri, Uri.parse(serverUrl))) return false;
            } catch (Exception ignored) {
            }
        }
        openExternal(uri);
        return true;
    }

    private boolean sameOrigin(Uri a, Uri b) {
        String schemeA = a.getScheme() == null ? "" : a.getScheme().toLowerCase();
        String schemeB = b.getScheme() == null ? "" : b.getScheme().toLowerCase();
        if (!(schemeA.equals("http") || schemeA.equals("https"))) return false;
        if (!schemeA.equals(schemeB)) return false;
        String hostA = a.getHost();
        String hostB = b.getHost();
        if (hostA == null || hostB == null || !hostA.equalsIgnoreCase(hostB)) return false;
        return effectivePort(a) == effectivePort(b);
    }

    private int effectivePort(Uri uri) {
        int port = uri.getPort();
        if (port > 0) return port;
        return "https".equalsIgnoreCase(uri.getScheme()) ? 443 : 80;
    }

    private void openExternal(Uri uri) {
        if (uri == null) return;
        try {
            Intent intent = new Intent(Intent.ACTION_VIEW, uri);
            intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(intent);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "没有可以打开这个链接的应用", Toast.LENGTH_SHORT).show();
        } catch (Exception e) {
            Toast.makeText(this, "打开链接失败", Toast.LENGTH_SHORT).show();
        }
    }

    private void flushShare() {
        if (pendingShare == null || !pageLoaded || webView == null) return;
        if (shareRetries > 10) {
            pendingShare = null;
            Toast.makeText(this, "分享内容未能填入，请打开后手动粘贴。", Toast.LENGTH_LONG).show();
            return;
        }
        final String text = pendingShare;
        String js = "(function(){ try { if (window.BiliSongApp && window.BiliSongApp.fillAndAnalyze) { window.BiliSongApp.fillAndAnalyze("
                + JSONObject.quote(text) + "); return true; } } catch (e) {} return false; })()";
        webView.evaluateJavascript(js, value -> {
            if ("true".equals(value)) {
                pendingShare = null;
                shareRetries = 0;
            } else if (pageLoaded) {
                shareRetries++;
                ui.postDelayed(MainActivity.this::flushShare, 450);
            }
        });
    }

    @Override
    public void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        String text = extractShareText(intent);
        if (text == null) return;
        pendingShare = text;
        shareRetries = 0;
        if (pageLoaded) {
            flushShare();
        } else {
            Toast.makeText(this, "已收到分享内容，页面加载后会自动识别。", Toast.LENGTH_SHORT).show();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (webView != null) {
            webView.onResume();
            long now = System.currentTimeMillis();
            if (pageLoaded && now - lastResumeAt > 1500) {
                lastResumeAt = now;
                webView.evaluateJavascript(
                        "window.BiliSongApp && window.BiliSongApp.refreshFromResume && window.BiliSongApp.refreshFromResume();",
                        null);
            }
        }
    }

    @Override
    protected void onPause() {
        if (webView != null) {
            webView.onPause();
            CookieManager cookies = CookieManager.getInstance();
            cookies.flush();
        }
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        destroyed = true;
        executor.shutdownNow();
        destroyWebView();
        super.onDestroy();
    }

    private void destroyWebView() {
        if (webView != null) {
            WebView old = webView;
            webView = null;
            try {
                old.stopLoading();
                old.setWebChromeClient(null);
                old.loadUrl("about:blank");
                old.removeAllViews();
                old.destroy();
            } catch (Exception ignored) {
            }
        }
    }

    // ------------------------------------------------------------------
    // 菜单、返回键
    // ------------------------------------------------------------------

    @Override
    public boolean onCreateOptionsMenu(Menu menu) {
        menu.clear();
        menu.add(0, MENU_REFRESH, 0, "刷新页面");
        menu.add(0, MENU_ABOUT, 9, "使用说明");
        return true;
    }

    @Override
    public boolean onOptionsItemSelected(MenuItem item) {
        switch (item.getItemId()) {
            case MENU_REFRESH:
                retryOrReload();
                return true;
            case MENU_ABOUT:
                showAbout();
                return true;
            default:
                return super.onOptionsItemSelected(item);
        }
    }

    private void showAbout() {
        new AlertDialog.Builder(this)
                .setTitle("B站听歌 · 独立手机版 " + VERSION)
                .setMessage("1. 打开应用即可使用，识歌、收藏、历史与音乐账号都在手机本地运行。\n"
                        + "2. 不需要电脑，不需要连接同一个 Wi-Fi，也不需要扫码配对。\n"
                        + "3. 可以从 B 站「分享 → 分享到 B站听歌」，直接把视频交给应用识别。\n\n"
                        + "网易云、QQ 音乐、酷狗音乐请分别点右上角账号按钮扫码登录；"
                        + "登录信息和收藏保存在手机应用私有目录。")
                .setPositiveButton("知道了", null)
                .show();
    }

    private void handleExitBack() {
        long now = System.currentTimeMillis();
        if (lastBackPressed > 0 && now - lastBackPressed < 2000) {
            lastBackPressed = 0;
            finishFromBack();
        } else {
            lastBackPressed = now;
            Toast.makeText(this, "再按一次退出", Toast.LENGTH_SHORT).show();
        }
    }

    private void finishFromBack() {
        super.onBackPressed();
    }

    @Override
    public void onBackPressed() {
        if (webView == null) {
            super.onBackPressed();
            return;
        }
        webView.evaluateJavascript(
                "(window.BiliSongApp && window.BiliSongApp.handleBack) ? String(window.BiliSongApp.handleBack()) : 'false'",
                value -> {
                    if ("\"true\"".equals(value)) return;
                    handleExitBack();
                });
    }
}
