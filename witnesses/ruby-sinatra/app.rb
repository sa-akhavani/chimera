# frozen_string_literal: true
# ruby-sinatra witness: Rack::Multipart.
#
# Rack is the substrate under every Ruby web framework, so this witness and
# ruby-rails share a parser. The pairing is deliberate: it separates Rack's
# parsing from Rails' parameter layer on top of it.

require 'sinatra/base'
require 'json'
require 'rexml/document'
require 'rack'

WITNESS = 'ruby-sinatra'
MAX_VALUE = 4096

def mk_field(name, value, kind = 'text', filename = nil)
  text = value.nil? ? '' : value.to_s.dup.force_encoding('BINARY')
  {
    'name' => name.to_s.dup.force_encoding('BINARY'),
    'value' => text[0, MAX_VALUE],
    'kind' => kind,
    'filename' => filename&.to_s,
    'value_truncated' => text.bytesize > MAX_VALUE
  }
end

# Children of the document element, in order: tag is the name, text content the
# value; attributes become tag@attr.
#
# REXML is Ruby's stdlib XML parser -- what a Rack app reaches for without
# adding Nokogiri. Entity expansion is left at the default on purpose: what the
# default does is the measurement.
def fields_from_xml(raw)
  doc = REXML::Document.new(raw)
  root = doc.root
  return [[], nil] if root.nil?

  out = []
  root.elements.each do |child|
    out << mk_field(child.name, child.text.to_s, 'text')
    child.attributes.each do |attr, value|
      out << mk_field("#{child.name}@#{attr}", value.to_s, 'text')
    end
  end
  [out, nil]
rescue StandardError, ScriptError => e
  [[], "#{e.class}: #{e.message}"[0, 400]]
end

# Top-level JSON object members, in order. Ruby hashes preserve insertion
# order, so member order survives; a duplicate name does not -- later wins.
def fields_from_json(raw)
  doc = JSON.parse(raw)
  doc = doc.first if doc.is_a?(Array)
  return [[], nil] unless doc.is_a?(Hash)

  out = doc.map do |name, value|
    rendered = value.is_a?(Hash) || value.is_a?(Array) ? JSON.generate(value) : value
    mk_field(name, rendered, 'text')
  end
  [out, nil]
rescue StandardError, ScriptError => e
  [[], "#{e.class}: #{e.message}"[0, 400]]
end

def body_kind(content_type)
  ct = content_type.to_s.downcase
  return 'multipart'  if ct.include?('multipart/')
  return 'urlencoded' if ct.include?('urlencoded')
  return 'json'       if ct.include?('json')
  return 'xml'        if ct.include?('xml')

  'other'
end

class Echo < Sinatra::Base
  set :show_exceptions, false
  set :raise_errors, false
  set :logging, false

  # Every method, every path -- method interchangeability replays the matrix.
  %i[get post put delete patch options head].each do |verb|
    send(verb, '/*') { echo }
    send(verb, '/') { echo }
  end

  def echo
    fields = []
    parse_error = nil
    body_len = 0

    kind = body_kind(request.content_type)
    parser = 'rack-multipart'

    begin
      # Do NOT read the body first for the form types. Rack's multipart parser
      # consumes the input stream, and WEBrick's input object does not even
      # implement `rewind`, so reading first makes every request fail in the
      # harness rather than in the parser under test.
      body_len = request.content_length.to_i

      case kind
      when 'multipart', 'urlencoded', 'other'
        # request.params merges query and body into one Hash, collapsing
        # duplicates. POST-only params keep Rack's own ordering.
        parser = kind == 'urlencoded' ? 'rack-parse_query' : 'rack-multipart'
        request.POST.each do |name, value|
          if value.is_a?(Hash) && value.key?(:tempfile)
            fields << mk_field(name, value[:tempfile].read, 'file', value[:filename])
          elsif value.is_a?(Array)
            value.each { |v| fields << mk_field(name, v, 'text') }
          else
            fields << mk_field(name, value, 'text')
          end
        end
      when 'json'
        parser = 'ruby-json'
        raw = request.body.read.to_s
        body_len = raw.bytesize
        fields, parse_error = fields_from_json(raw)
      when 'xml'
        parser = 'ruby-rexml'
        raw = request.body.read.to_s
        body_len = raw.bytesize
        fields, parse_error = fields_from_xml(raw)
      end
    rescue StandardError, ScriptError, EOFError => e
      parse_error = "#{e.class}: #{e.message}"[0, 400]
    end

    doc = {
      'witness' => WITNESS,
      'lang' => 'ruby',
      'framework' => 'sinatra',
      'framework_version' => Sinatra::VERSION,
      'parser' => parser,
      'request_id' => request.env['HTTP_X_CHIMERA_ID'].to_s,
      'method' => request.request_method.to_s,
      'path' => request.path_info.to_s,
      'content_type' => request.content_type,
      'body_len' => body_len,
      'fields' => fields,
      'parse_error' => parse_error
    }

    content_type 'application/json'
    status 200
    JSON.generate(doc, ascii_only: true)
  end

  error do
    # A Rack- or Sinatra-level failure must still come back as a report.
    content_type 'application/json'
    status 200
    JSON.generate({
      'witness' => WITNESS, 'lang' => 'ruby', 'framework' => 'sinatra',
      'parser' => 'rack-multipart', 'fields' => [],
      'parse_error' => "framework error: #{env['sinatra.error']&.message}"[0, 400]
    }, ascii_only: true)
  end
end

# PORT is honoured so the fleet also runs under host networking, where every
# witness shares one namespace and cannot all bind 8080.
PORT = Integer(ENV.fetch('PORT', '8080'))

Echo.run!(host: '0.0.0.0', port: PORT, server: :webrick) if __FILE__ == $PROGRAM_NAME
