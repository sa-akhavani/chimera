// java-vertx target: Netty's HttpPostRequestDecoder.
//
// Paired against java-spring to separate the two big JVM parsers. Spring/Tomcat
// descends from commons-fileupload; Vert.x delegates to Netty's own decoder.
// They disagree, and on a JVM-heavy estate a proxy on one and an origin on the
// other is a real deployment.

package chimera;

import io.vertx.core.AbstractVerticle;
import io.vertx.core.Vertx;
import io.vertx.core.buffer.Buffer;
import io.vertx.core.http.HttpServer;
import io.vertx.core.http.HttpServerOptions;
import io.vertx.ext.web.FileUpload;
import io.vertx.ext.web.Router;
import io.vertx.ext.web.RoutingContext;
import io.vertx.ext.web.handler.BodyHandler;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;

public class EchoVerticle extends AbstractVerticle {

  private static final String TARGET = "java-vertx";
  private static final int MAX_VALUE = 4096;

  @Override
  public void start() {
    Router router = Router.router(vertx);

    router
        .route()
        .handler(
            BodyHandler.create()
                .setBodyLimit(16 * 1024 * 1024)
                .setMergeFormAttributes(true)
                // Keep uploads in memory-free temp files but still readable.
                .setDeleteUploadedFilesOnEnd(true));

    router.route().handler(this::echo);

    // A decoder failure arrives here; it must become a report, not a 400.
    router.route().failureHandler(this::failure);

    HttpServerOptions options =
        new HttpServerOptions()
            .setPort(listenPort())
            .setHost("0.0.0.0")
            .setHandle100ContinueAutomatically(false);

    HttpServer server = vertx.createHttpServer(options);
    server.requestHandler(router).listen();
  }

  private void echo(RoutingContext ctx) {
    List<String> fields = new ArrayList<>();
    String parseError = null;
    int bodyLen = 0;

    try {
      Buffer body = ctx.body() == null ? null : ctx.body().buffer();
      bodyLen = body == null ? 0 : body.length();

      for (Map.Entry<String, String> entry : ctx.request().formAttributes()) {
        fields.add(field(entry.getKey(), entry.getValue(), "text", null));
      }
      for (FileUpload upload : ctx.fileUploads()) {
        String content = "";
        try {
          Buffer data = vertx.fileSystem().readFileBlocking(upload.uploadedFileName());
          content = new String(data.getBytes(), StandardCharsets.ISO_8859_1);
          bodyLen += data.length();
        } catch (Exception ignored) {
          // Part was accepted but never written; report it with empty content.
        }
        fields.add(field(upload.name(), content, "file", upload.fileName()));
      }
    } catch (Exception e) {
      parseError = truncate(e.getClass().getSimpleName() + ": " + e.getMessage());
    }

    respond(ctx, fields, parseError, bodyLen);
  }

  private void failure(RoutingContext ctx) {
    Throwable cause = ctx.failure();
    String message =
        cause == null
            ? "vertx refused the request: HTTP " + ctx.statusCode()
            : cause.getClass().getSimpleName() + ": " + cause.getMessage();
    respond(ctx, new ArrayList<>(), truncate(message), 0);
  }

  private void respond(RoutingContext ctx, List<String> fields, String parseError, int bodyLen) {
    String contentType = ctx.request().getHeader("Content-Type");
    String body =
        "{"
            + "\"target\":\"" + TARGET + "\","
            + "\"lang\":\"java\","
            + "\"framework\":\"vertx\","
            + "\"framework_version\":\"" + esc(io.vertx.core.impl.launcher.commands.VersionCommand.getVersion()) + "\","
            + "\"parser\":\"netty-HttpPostRequestDecoder\","
            + "\"request_id\":\"" + esc(ctx.request().getHeader("X-Chimera-Id")) + "\","
            + "\"method\":\"" + esc(String.valueOf(ctx.request().method())) + "\","
            + "\"path\":\"" + esc(ctx.request().path()) + "\","
            + "\"content_type\":" + (contentType == null ? "null" : "\"" + esc(contentType) + "\"") + ","
            + "\"body_len\":" + bodyLen + ","
            + "\"fields\":[" + String.join(",", fields) + "],"
            + "\"parse_error\":" + (parseError == null ? "null" : "\"" + esc(parseError) + "\"")
            + "}";

    if (!ctx.response().ended()) {
      ctx.response()
          .setStatusCode(200)
          .putHeader("content-type", "application/json")
          .end(body);
    }
  }

  private static String truncate(String s) {
    if (s == null) {
      return null;
    }
    return s.length() > 400 ? s.substring(0, 400) : s;
  }

  private static String field(String name, String value, String kind, String filename) {
    boolean truncated = value != null && value.length() > MAX_VALUE;
    String v = value == null ? "" : (truncated ? value.substring(0, MAX_VALUE) : value);
    return "{\"name\":\"" + esc(name) + "\",\"value\":\"" + esc(v) + "\",\"kind\":\"" + kind
        + "\",\"filename\":" + (filename == null ? "null" : "\"" + esc(filename) + "\"")
        + ",\"value_truncated\":" + truncated + "}";
  }

  private static String esc(String s) {
    if (s == null) {
      return "";
    }
    StringBuilder sb = new StringBuilder(s.length() + 16);
    for (int i = 0; i < s.length(); i++) {
      char c = s.charAt(i);
      switch (c) {
        case '"' -> sb.append("\\\"");
        case '\\' -> sb.append("\\\\");
        case '\n' -> sb.append("\\n");
        case '\r' -> sb.append("\\r");
        case '\t' -> sb.append("\\t");
        default -> {
          if (c < 0x20 || c > 0x7e) {
            sb.append(String.format("\\u%04x", (int) c));
          } else {
            sb.append(c);
          }
        }
      }
    }
    return sb.toString();
  }

  /** Honours PORT so the fleet also runs under host networking. */
  private static int listenPort() {
    String port = System.getenv("PORT");
    if (port == null || port.isEmpty()) {
      return 8080;
    }
    try {
      return Integer.parseInt(port);
    } catch (NumberFormatException e) {
      return 8080;
    }
  }

  public static void main(String[] args) {
    Vertx.vertx().deployVerticle(new EchoVerticle());
  }
}
