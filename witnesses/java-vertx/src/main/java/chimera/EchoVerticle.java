// java-vertx witness: Netty's HttpPostRequestDecoder.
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

  private static final String WITNESS = "java-vertx";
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
    String kind = bodyKind(ctx.request().getHeader("Content-Type"));
    String parser = "netty-HttpPostRequestDecoder";

    try {
      Buffer body = ctx.body() == null ? null : ctx.body().buffer();
      bodyLen = body == null ? 0 : body.length();

      if ("json".equals(kind)) {
        // Vert.x bundles Jackson; JsonObject wraps a LinkedHashMap, so member
        // order survives.
        parser = "vertx-jackson";
        try {
          io.vertx.core.json.JsonObject json = body == null
              ? new io.vertx.core.json.JsonObject()
              : body.toJsonObject();
          for (String name : json.fieldNames()) {
            Object value = json.getValue(name);
            fields.add(field(name, value == null ? "null" : value.toString(),
                "text", null));
          }
        } catch (Exception e) {
          parseError = truncate(e.getClass().getSimpleName() + ": " + e.getMessage());
        }
        respond(ctx, fields, parseError, bodyLen, parser);
        return;
      }

      if ("xml".equals(kind)) {
        parser = "jaxp-DocumentBuilder";
        StringBuilder xmlError = new StringBuilder();
        fields.addAll(fieldsFromXml(body == null ? new byte[0] : body.getBytes(), xmlError));
        if (xmlError.length() > 0) {
          parseError = xmlError.toString();
        }
        respond(ctx, fields, parseError, bodyLen, parser);
        return;
      }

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

    respond(ctx, fields, parseError, bodyLen, parser);
  }

  private void failure(RoutingContext ctx) {
    Throwable cause = ctx.failure();
    String message =
        cause == null
            ? "vertx refused the request: HTTP " + ctx.statusCode()
            : cause.getClass().getSimpleName() + ": " + cause.getMessage();
    respond(ctx, new ArrayList<>(), truncate(message), 0,
        "netty-HttpPostRequestDecoder");
  }

  private void respond(
      RoutingContext ctx, List<String> fields, String parseError, int bodyLen,
      String parser) {
    String contentType = ctx.request().getHeader("Content-Type");
    String body =
        "{"
            + "\"witness\":\"" + WITNESS + "\","
            + "\"lang\":\"java\","
            + "\"framework\":\"vertx\","
            + "\"framework_version\":\"" + esc(io.vertx.core.impl.launcher.commands.VersionCommand.getVersion()) + "\","
            + "\"parser\":\"" + esc(parser) + "\","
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

/**
   * Children of the document element, in order: tag is the name, text content
   * the value; attributes become tag@attr.
   *
   * JAXP's DocumentBuilder is the JDK's default XML parser. No secure-processing
   * hardening is applied deliberately -- what the default does, including
   * whether it resolves external entities, is the behaviour under test.
   */
  private static List<String> fieldsFromXml(byte[] raw, StringBuilder error) {
    List<String> out = new ArrayList<>();
    try {
      javax.xml.parsers.DocumentBuilderFactory factory =
          javax.xml.parsers.DocumentBuilderFactory.newInstance();
      javax.xml.parsers.DocumentBuilder builder = factory.newDocumentBuilder();
      builder.setErrorHandler(null);
      org.w3c.dom.Document doc =
          builder.parse(new java.io.ByteArrayInputStream(raw));
      org.w3c.dom.Element root = doc.getDocumentElement();
      if (root == null) {
        return out;
      }
      org.w3c.dom.NodeList children = root.getChildNodes();
      for (int i = 0; i < children.getLength(); i++) {
        org.w3c.dom.Node node = children.item(i);
        if (node.getNodeType() != org.w3c.dom.Node.ELEMENT_NODE) {
          continue;
        }
        org.w3c.dom.Element child = (org.w3c.dom.Element) node;
        out.add(field(child.getNodeName(), child.getTextContent(), "text", null));
        org.w3c.dom.NamedNodeMap attrs = child.getAttributes();
        for (int a = 0; a < attrs.getLength(); a++) {
          org.w3c.dom.Node attr = attrs.item(a);
          out.add(field(
              child.getNodeName() + "@" + attr.getNodeName(),
              attr.getNodeValue(), "text", null));
        }
      }
    } catch (Exception e) {
      error.append(e.getClass().getSimpleName()).append(": ").append(e.getMessage());
    }
    return out;
  }

  /** Coarse Content-Type dispatch, substring-wise and case-insensitive. */
  private static String bodyKind(String contentType) {
    String ct = contentType == null ? "" : contentType.toLowerCase();
    if (ct.contains("multipart/")) {
      return "multipart";
    }
    if (ct.contains("urlencoded")) {
      return "urlencoded";
    }
    if (ct.contains("json")) {
      return "json";
    }
    if (ct.contains("xml")) {
      return "xml";
    }
    return "other";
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
