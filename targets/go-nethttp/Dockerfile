FROM golang:1.23-alpine AS build
WORKDIR /src
COPY go-nethttp/go.mod .
RUN go mod download
COPY go-nethttp/main.go .
RUN CGO_ENABLED=0 go build -o /out/server .

FROM gcr.io/distroless/static-debian12
COPY --from=build /out/server /server
EXPOSE 8080
ENTRYPOINT ["/server"]
