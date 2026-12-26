// go-nethttp target: the standard library's mime/multipart.
//
// net/http is the substrate most Go frameworks sit on, so this target is the
// control: a split between it and go-gin is framework glue, a split between it
// and go-fiber (fasthttp) is a genuinely different parser.
package main

import (
	"encoding/json"
	"io"
	"net/http"
	"net/url"
	"os"
	"runtime"
	"strings"
)

const target = "go-nethttp"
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
	Target           string  `json:"target"`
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

	if strings.Contains(strings.ToLower(ctype), "multipart/") {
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
		if strings.Contains(strings.ToLower(ctype), "urlencoded") {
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
		Target: target, Lang: "go", Framework: "net/http",
		FrameworkVersion: runtime.Version(), Parser: "mime/multipart",
		RequestID: r.Header.Get("X-Chimera-Id"),
		Method:    r.Method, Path: r.URL.Path,
		ContentType: strPtr(ctype), BodyLen: bodyLen,
		Fields: fields, ParseError: errPtr(parseErr),
	}

	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(http.StatusOK)
	_ = json.NewEncoder(w).Encode(rep)
}

// listenAddr honours PORT so the fleet also runs under host networking, where
// every target shares one namespace and cannot all bind 8080.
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
