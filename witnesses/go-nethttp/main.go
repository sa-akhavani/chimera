// go-nethttp witness: the standard library's mime/multipart.
//
// net/http is the substrate most Go frameworks sit on, so this witness is the
// control: a split between it and go-gin is framework glue, a split between it
// and go-fiber (fasthttp) is a genuinely different parser.
package main

import (
	"bytes"
	"encoding/json"
	"encoding/xml"
	"io"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strings"
)

const witness = "go-nethttp"
const maxValue = 4096
const maxMemory = 10 << 20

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

func handler(w http.ResponseWriter, r *http.Request) {
	fields := []Field{}
	var parseErr error
	bodyLen := 0

	ctype := r.Header.Get("Content-Type")
	kind := bodyKind(ctype)
	parser := "mime/multipart"

	if kind == "multipart" {
		// Reader(), not ParseMultipartForm: the reader preserves part order,
		// while MultipartForm.Value is a map and Go randomises map iteration.
		// Field order is load-bearing for the oracle.
		mr, err := r.MultipartReader()
		if err != nil {
			parseErr = err
		} else {
			for {
				part, err := mr.NextPart()
				if err == io.EOF {
					break
				}
				if err != nil {
					parseErr = err
					break
				}
				content, readErr := io.ReadAll(io.LimitReader(part, maxMemory))
				bodyLen += len(content)
				kind := "text"
				var fn *string
				if part.FileName() != "" {
					kind = "file"
					name := part.FileName()
					fn = &name
				}
				fields = append(fields, mkField(part.FormName(), string(content), kind, fn))
				part.Close()
				if readErr != nil {
					parseErr = readErr
					break
				}
			}
		}
	} else {
		raw, _ := io.ReadAll(io.LimitReader(r.Body, maxMemory))
		bodyLen = len(raw)

		switch kind {
		case "json":
			// encoding/json via a token stream, so member order survives.
			parser = "go-encoding/json"
			jsonFields, err := fieldsFromJSON(raw)
			fields = append(fields, jsonFields...)
			if err != nil {
				parseErr = err
			}
		case "xml":
			parser = "go-encoding/xml"
			xmlFields, err := fieldsFromXML(raw)
			fields = append(fields, xmlFields...)
			if err != nil {
				parseErr = err
			}
		case "urlencoded", "other":
			parser = "go-net/url"
			// Split first, decode per pair. net/http's PostForm is a map and Go
			// randomises map iteration, which would scramble the field order the
			// oracle depends on.
			for _, pair := range strings.Split(string(raw), "&") {
				if pair == "" {
					continue
				}
				rawName, rawValue, _ := strings.Cut(pair, "=")
				name, errN := url.QueryUnescape(rawName)
				value, errV := url.QueryUnescape(rawValue)
				if errN != nil || errV != nil {
					// Report the decoder's refusal verbatim; do not fall back to
					// the undecoded bytes, which would hide the disagreement.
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
	}

	rep := Report{
		Witness: witness, Lang: "go", Framework: "net/http",
		FrameworkVersion: runtime.Version(), Parser: parser,
		RequestID: r.Header.Get("X-Chimera-Id"),
		Method:    r.Method, Path: r.URL.Path,
		ContentType: strPtr(ctype), BodyLen: bodyLen,
		Fields: fields, ParseError: errPtr(parseErr),
	}

	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	_ = json.NewEncoder(w).Encode(rep)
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
	mux := http.NewServeMux()
	mux.HandleFunc("/", handler)
	server := &http.Server{Addr: listenAddr(), Handler: mux}
	_ = server.ListenAndServe()
}
