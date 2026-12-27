// go-fiber witness: fasthttp.
//
// The most valuable Go slot on the fleet. fasthttp is a complete,
// independent reimplementation of HTTP/1.1 -- it does not use net/http at all
// -- so it is the one Go witness whose disagreements with the other two are
// about the protocol parser rather than framework glue.
package main

import (
	"bytes"
	"encoding/json"
	"encoding/xml"
	"io"
	"net/url"
	"os"
	"runtime"
	"strings"

	"github.com/gofiber/fiber/v2"
)

const witness = "go-fiber"
const maxValue = 4096

type Field struct {
	Name           string  `json:"name"`
	Value          string  `json:"value"`
	Kind           string  `json:"kind"`
	Filename       *string `json:"filename"`
	ValueTruncated bool    `json:"value_truncated"`
}

type Report struct {
	Witness           string  `json:"witness"`
	Lang             string  `json:"lang"`
	Framework        string  `json:"framework"`
	FrameworkVersion string  `json:"framework_version"`
	Parser           string  `json:"parser"`
	RequestID        string  `json:"request_id"`
	Method           string  `json:"method"`
	Path             string  `json:"path"`
	ContentType      *string `json:"content_type"`
	BodyLen          int     `json:"body_len"`
	Fields           []Field `json:"fields"`
	ParseError       *string `json:"parse_error"`
}

func mkField(name, value, kind string, filename *string) Field {
	truncated := len(value) > maxValue
	if truncated {
		value = value[:maxValue]
	}
	return Field{Name: name, Value: value, Kind: kind, Filename: filename, ValueTruncated: truncated}
}

func errPtr(err error) *string {
	if err == nil {
		return nil
	}
	s := err.Error()
	if len(s) > 400 {
		s = s[:400]
	}
	return &s
}

func strPtr(s string) *string {
	if s == "" {
		return nil
	}
	return &s
}

func handler(c *fiber.Ctx) error {
	fields := []Field{}
	var parseErr error

	ctype := string(c.Request().Header.ContentType())
	body := c.Body()
	kind := bodyKind(ctype)
	parser := "fasthttp"

	switch kind {
	case "multipart":
		// Caveat, recorded here because it affects how a finding must be read:
		// fasthttp exposes parts as maps, and Go randomises map iteration, so
		// true emission order is not recoverable from this API. Keys are sorted
		// for determinism. A reordering finding involving go-fiber therefore
		// needs confirmation against the raw bytes before it is believed; an
		// accept/reject or content finding is unaffected.
		form, err := c.MultipartForm()
		if err != nil {
			parseErr = err
			break
		}
		for _, name := range sortedKeys(form.Value) {
			for _, value := range form.Value[name] {
				fields = append(fields, mkField(name, value, "text", nil))
			}
		}
		for _, name := range sortedKeys(form.File) {
			for _, fh := range form.File[name] {
				fn := fh.Filename
				content := make([]byte, 0)
				if opened, oerr := fh.Open(); oerr == nil {
					buf := make([]byte, fh.Size)
					n, _ := opened.Read(buf)
					content = buf[:n]
					opened.Close()
				}
				fields = append(fields, mkField(name, string(content), "file", &fn))
			}
		}

	case "json":
		// encoding/json via a token stream, so member order survives.
		parser = "go-encoding/json"
		jsonFields, err := fieldsFromJSON(body)
		fields = append(fields, jsonFields...)
		if err != nil {
			parseErr = err
		}

	case "xml":
		parser = "go-encoding/xml"
		xmlFields, err := fieldsFromXML(body)
		fields = append(fields, xmlFields...)
		if err != nil {
			parseErr = err
		}

	case "urlencoded", "other":
		parser = "go-net/url"
		for _, pair := range strings.Split(string(body), "&") {
			if pair == "" {
				continue
			}
			rawName, rawValue, _ := strings.Cut(pair, "=")
			name, errN := url.QueryUnescape(rawName)
			value, errV := url.QueryUnescape(rawValue)
			if errN != nil || errV != nil {
				if parseErr == nil {
					if errN != nil {
						parseErr = errN
					} else {
						parseErr = errV
					}
				}
				continue
			}
			fields = append(fields, mkField(name, value, "text", nil))
		}
	}

	rep := Report{
		Witness: witness, Lang: "go", Framework: "fiber",
		FrameworkVersion: runtime.Version(), Parser: parser,
		RequestID: c.Get("X-Chimera-Id"),
		Method:    c.Method(), Path: c.Path(),
		ContentType: strPtr(ctype), BodyLen: len(body),
		Fields: fields, ParseError: errPtr(parseErr),
	}

	return c.Status(fiber.StatusOK).JSON(rep)
}

func sortedKeys[V any](m map[string]V) []string {
	keys := make([]string, 0, len(m))
	for k := range m {
		keys = append(keys, k)
	}
	for i := 1; i < len(keys); i++ {
		for j := i; j > 0 && keys[j] < keys[j-1]; j-- {
			keys[j], keys[j-1] = keys[j-1], keys[j]
		}
	}
	return keys
}

// fieldsFromJSON reads the top-level object's members IN ORDER.
//
// json.Unmarshal into a map would lose that: Go randomises map iteration, and
// the oracle's success criterion is about the FIRST field. json.Decoder's token
// stream preserves the order the bytes carry.
func fieldsFromJSON(raw []byte) ([]Field, error) {
	out := []Field{}
	dec := json.NewDecoder(bytes.NewReader(raw))
	dec.UseNumber()

	tok, err := dec.Token()
	if err != nil {
		return out, err
	}
	// A top-level array: step into its first object, matching the other witnesses.
	if delim, ok := tok.(json.Delim); ok && delim == '[' {
		tok, err = dec.Token()
		if err != nil {
			return out, err
		}
	}
	delim, ok := tok.(json.Delim)
	if !ok || delim != '{' {
		return out, nil
	}

	for dec.More() {
		keyTok, err := dec.Token()
		if err != nil {
			return out, err
		}
		key, _ := keyTok.(string)
		var value json.RawMessage
		if err := dec.Decode(&value); err != nil {
			return out, err
		}
		text := string(value)
		if len(text) >= 2 && text[0] == '"' {
			var unquoted string
			if json.Unmarshal(value, &unquoted) == nil {
				text = unquoted
			}
		}
		out = append(out, mkField(key, text, "text", nil))
	}
	return out, nil
}

// fieldsFromXML reads the document element's children in order: tag is the
// name, character data the value. Attributes are reported as tag@attr, because
// a parser that folds an attribute into element content is worth catching.
//
// encoding/xml is Go's only XML parser and is what any Go service would use.
// It rejects a non-UTF-8 encoding declaration unless a CharsetReader is set;
// none is set here deliberately -- that refusal is the behaviour under test.
func fieldsFromXML(raw []byte) ([]Field, error) {
	out := []Field{}
	dec := xml.NewDecoder(bytes.NewReader(raw))

	depth := 0
	var current string
	var text strings.Builder
	var pending []Field

	for {
		tok, err := dec.Token()
		if err == io.EOF {
			break
		}
		if err != nil {
			return out, err
		}
		switch element := tok.(type) {
		case xml.StartElement:
			depth++
			if depth == 2 {
				current = element.Name.Local
				text.Reset()
				pending = nil
				for _, attr := range element.Attr {
					pending = append(pending, mkField(
						current+"@"+attr.Name.Local, attr.Value, "text", nil))
				}
			}
		case xml.CharData:
			if depth == 2 {
				text.Write(element)
			}
		case xml.EndElement:
			if depth == 2 && current != "" {
				out = append(out, mkField(current, text.String(), "text", nil))
				out = append(out, pending...)
				current = ""
			}
			depth--
		}
	}
	return out, nil
}

// bodyKind dispatches on Content-Type, substring-wise and case-insensitively,
// matching what most frameworks actually do.
func bodyKind(contentType string) string {
	ct := strings.ToLower(contentType)
	switch {
	case strings.Contains(ct, "multipart/"):
		return "multipart"
	case strings.Contains(ct, "urlencoded"):
		return "urlencoded"
	case strings.Contains(ct, "json"):
		return "json"
	case strings.Contains(ct, "xml"):
		return "xml"
	}
	return "other"
}

// listenAddr honours PORT so the fleet also runs under host networking, where
// every witness shares one namespace and cannot all bind 8080.
func listenAddr() string {
	port := os.Getenv("PORT")
	if port == "" {
		port = "8080"
	}
	return "0.0.0.0:" + port
}

func main() {
	app := fiber.New(fiber.Config{
		DisableStartupMessage: true,
		BodyLimit:             10 << 20,
		// Never answer with Fiber's own error page: the oracle needs a report.
		ErrorHandler: func(c *fiber.Ctx, err error) error {
			return c.Status(fiber.StatusOK).JSON(Report{
				Witness: witness, Lang: "go", Framework: "fiber",
				Parser: "fasthttp", Fields: []Field{},
				Method: c.Method(), Path: c.Path(),
				ParseError: errPtr(err),
			})
		},
	})
	app.All("/*", handler)
	app.All("/", handler)
	_ = app.Listen(listenAddr())
}
