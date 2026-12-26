// java-spring target: Tomcat's multipart handling (commons-fileupload lineage).
//
// Spring Boot's default embedded container is Tomcat, and Tomcat -- not Spring --
// parses multipart bodies. The request is taken as a raw HttpServletRequest so
// Spring's own argument resolution cannot normalise anything before the parser's
// output is read.

package chimera;

import jakarta.servlet.http.HttpServletRequest;
import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.RequestMapping;
import org.springframework.web.bind.annotation.RequestMethod;
import org.springframework.web.bind.annotation.RestController;
import org.springframework.web.multipart.MultipartHttpServletRequest;

@SpringBootApplication
@RestController
public class EchoApplication {

  private static final String TARGET = "java-spring";
  private static final int MAX_VALUE = 4096;

  public static void main(String[] args) {
    SpringApplication app = new SpringApplication(EchoApplication.class);
    app.setLogStartupInfo(false);
    app.run(args);
  }

  @RequestMapping(
      value = "/**",
      method = {
        RequestMethod.GET, RequestMethod.POST, RequestMethod.PUT, RequestMethod.DELETE,
        RequestMethod.PATCH, RequestMethod.OPTIONS, RequestMethod.HEAD, RequestMethod.TRACE
      })
  public ResponseEntity<String> echo(HttpServletRequest request) {
    List<String> fields = new ArrayList<>();
    String parseError = null;
    int bodyLen = 0;

    try {
      if (request instanceof MultipartHttpServletRequest multipart) {
        for (Map.Entry<String, List<org.springframework.web.multipart.MultipartFile>> entry :
            multipart.getMultiFileMap().entrySet()) {
          for (org.springframework.web.multipart.MultipartFile file : entry.getValue()) {
            byte[] content = file.getBytes();
            bodyLen += content.length;
            fields.add(
                field(
                    entry.getKey(),
                    new String(content, StandardCharsets.ISO_8859_1),
                    "file",
                    file.getOriginalFilename()));
          }
        }
        for (Map.Entry<String, String[]> entry : multipart.getParameterMap().entrySet()) {
          for (String value : entry.getValue()) {
            fields.add(field(entry.getKey(), value, "text", null));
          }
        }
      } else {
        byte[] raw = readAll(request.getInputStream());
        bodyLen = raw.length;
        String ctype = request.getContentType();
        if (ctype != null && ctype.toLowerCase().contains("urlencoded")) {
          // getParameterMap() runs Tomcat's own urlencoded parser.
          for (Map.Entry<String, String[]> entry : request.getParameterMap().entrySet()) {
            for (String value : entry.getValue()) {
              fields.add(field(entry.getKey(), value, "text", null));
            }
          }
        }
      }
    } catch (Exception e) {
      parseError = (e.getClass().getSimpleName() + ": " + e.getMessage());
      if (parseError.length() > 400) {
        parseError = parseError.substring(0, 400);
      }
    }

    String body =
        "{"
            + "\"target\":\"" + TARGET + "\","
            + "\"lang\":\"java\","
            + "\"framework\":\"spring-boot\","
            + "\"framework_version\":\"" + esc(SpringApplication.class.getPackage().getImplementationVersion()) + "\","
            + "\"parser\":\"tomcat-fileupload\","
            + "\"request_id\":\"" + esc(request.getHeader("X-Chimera-Id")) + "\","
            + "\"method\":\"" + esc(request.getMethod()) + "\","
            + "\"path\":\"" + esc(request.getRequestURI()) + "\","
            + "\"content_type\":" + (request.getContentType() == null ? "null" : "\"" + esc(request.getContentType()) + "\"") + ","
            + "\"body_len\":" + bodyLen + ","
            + "\"fields\":[" + String.join(",", fields) + "],"
            + "\"parse_error\":" + (parseError == null ? "null" : "\"" + esc(parseError) + "\"")
            + "}";

    return ResponseEntity.ok().contentType(MediaType.APPLICATION_JSON).body(body);
  }

  private static byte[] readAll(InputStream in) throws java.io.IOException {
    ByteArrayOutputStream out = new ByteArrayOutputStream();
    byte[] buf = new byte[8192];
    int n;
    while ((n = in.read(buf)) > 0) {
      out.write(buf, 0, n);
    }
    return out.toByteArray();
  }

  private static String field(String name, String value, String kind, String filename) {
    boolean truncated = value != null && value.length() > MAX_VALUE;
    String v = value == null ? "" : (truncated ? value.substring(0, MAX_VALUE) : value);
    return "{\"name\":\"" + esc(name) + "\",\"value\":\"" + esc(v) + "\",\"kind\":\"" + kind
        + "\",\"filename\":" + (filename == null ? "null" : "\"" + esc(filename) + "\"")
        + ",\"value_truncated\":" + truncated + "}";
  }

  /** Escapes to pure ASCII JSON so a parsed control byte cannot break the body. */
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
}
