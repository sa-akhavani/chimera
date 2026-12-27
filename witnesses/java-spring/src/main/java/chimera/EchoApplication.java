// java-spring witness: Tomcat's multipart handling (commons-fileupload lineage).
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

  private static final String WITNESS = "java-spring";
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
    String kind = bodyKind(request.getContentType());
    String parser = "tomcat-fileupload";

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
      } else if ("urlencoded".equals(kind)) {
        // getParameterMap() runs Tomcat's own urlencoded parser -- and it must
        // be called BEFORE the stream is read. Reading getInputStream() first
        // consumes the body, so Tomcat finds nothing to parse and reports zero
        // fields for every request, which is indistinguishable from a parser
        // that considered the body and rejected it.
        parser = "tomcat-urlencoded";
        for (Map.Entry<String, String[]> entry : request.getParameterMap().entrySet()) {
          for (String value : entry.getValue()) {
            fields.add(field(entry.getKey(), value, "text", null));
          }
        }
        bodyLen = request.getContentLength() < 0 ? 0 : request.getContentLength();
      } else {
        byte[] raw = readAll(request.getInputStream());
        bodyLen = raw.length;

        if ("json".equals(kind)) {
          // Jackson is Spring Boot's bundled JSON mapper; ObjectNode preserves
          // member order (LinkedHashMap underneath).
          parser = "jackson-databind";
          try {
            com.fasterxml.jackson.databind.ObjectMapper mapper =
                new com.fasterxml.jackson.databind.ObjectMapper();
            com.fasterxml.jackson.databind.JsonNode root = mapper.readTree(raw);
            if (root != null && root.isArray() && root.size() > 0) {
              root = root.get(0);
            }
            if (root != null && root.isObject()) {
              java.util.Iterator<String> names = root.fieldNames();
              while (names.hasNext()) {
                String name = names.next();
                com.fasterxml.jackson.databind.JsonNode value = root.get(name);
                fields.add(field(
                    name, value.isTextual() ? value.asText() : value.toString(),
                    "text", null));
              }
            }
          } catch (Exception e) {
            parseError = e.getClass().getSimpleName() + ": " + e.getMessage();
          }
        } else if ("xml".equals(kind)) {
          parser = "jaxp-DocumentBuilder";
          StringBuilder xmlError = new StringBuilder();
          fields.addAll(fieldsFromXml(raw, xmlError));
          if (xmlError.length() > 0) {
            parseError = xmlError.toString();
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
            + "\"witness\":\"" + WITNESS + "\","
            + "\"lang\":\"java\","
            + "\"framework\":\"spring-boot\","
            + "\"framework_version\":\"" + esc(SpringApplication.class.getPackage().getImplementationVersion()) + "\","
            + "\"parser\":\"" + esc(parser) + "\","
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
