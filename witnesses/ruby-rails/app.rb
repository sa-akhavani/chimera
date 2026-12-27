# frozen_string_literal: true
# ruby-rails witness: ActionDispatch over Rack::Multipart.
#
# A single-file Rails application. The full framework is not needed -- what is
# needed is ActionDispatch::Request's parameter layer, which is where Rails
# differs from bare Rack: it re-keys nested names like a[b], applies its own
# encoding handling, and wraps Rack's parse errors in its own.

require 'action_dispatch'
require 'action_controller'
require 'json'
require 'rexml/document'
require 'rack'

WITNESS = 'ruby-rails'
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

class EchoApp
  def call(env)
    request = ActionDispatch::Request.new(env)
    fields = []
    parse_error = nil
    body_len = 0

    kind = body_kind(env['CONTENT_TYPE'])
    parser = 'actiondispatch'

    begin
      # Do NOT read the body first for the form types: ActionDispatch's parser
      # consumes the input stream, and a consumed stream makes it raise "bad
      # content body" for every request -- indistinguishable, from the outside,
      # from a very strict parser.
      body_len = env['CONTENT_LENGTH'].to_i

      case kind
      when 'multipart', 'urlencoded', 'other'
        parser = kind == 'urlencoded' ? 'actiondispatch-urlencoded' : 'actiondispatch'
        # request_parameters is ActionDispatch's body-parameter view: Rack
        # parses, Rails re-keys. Both layers can raise, and either is a result.
        request.request_parameters.each do |name, value|
          case value
          when ActionDispatch::Http::UploadedFile
            fields << mk_field(name, value.read, 'file', value.original_filename)
          when Array
            value.each { |v| fields << mk_field(name, v, 'text') }
          when Hash
            fields << mk_field(name, JSON.generate(value), 'text')
          else
            fields << mk_field(name, value, 'text')
          end
        end
      when 'json'
        # ActionDispatch registers a JSON param parser; going through
        # request_parameters measures Rails' own path, not a bare JSON.parse.
        parser = 'actiondispatch-json'
        request.request_parameters.each do |name, value|
          rendered = value.is_a?(Hash) || value.is_a?(Array) ? JSON.generate(value) : value
          fields << mk_field(name, rendered, 'text')
        end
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
      'framework' => 'rails',
      'framework_version' => (defined?(ActionPack::VERSION::STRING) ? ActionPack::VERSION::STRING : 'unknown'),
      'parser' => parser,
      'request_id' => env['HTTP_X_CHIMERA_ID'].to_s,
      'method' => (begin
        request.request_method.to_s
      rescue StandardError
        env['REQUEST_METHOD'].to_s
      end),
      'path' => env['PATH_INFO'].to_s,
      'content_type' => env['CONTENT_TYPE'],
      'body_len' => body_len,
      'fields' => fields,
      'parse_error' => parse_error
    }

    body = JSON.generate(doc, ascii_only: true)
    [200, { 'content-type' => 'application/json', 'content-length' => body.bytesize.to_s }, [body]]
  rescue StandardError, ScriptError => e
    # Nothing above may escape: a 500 would read as reject_server and hide
    # whether the parser ever ran.
    body = JSON.generate({
      'witness' => WITNESS, 'lang' => 'ruby', 'framework' => 'rails',
      'parser' => 'actiondispatch', 'fields' => [],
      'parse_error' => "framework error: #{e.class}: #{e.message}"[0, 400]
    }, ascii_only: true)
    [200, { 'content-type' => 'application/json' }, [body]]
  end
end

if __FILE__ == $PROGRAM_NAME
  require 'webrick'
  require 'rackup'
  Rackup::Handler::WEBrick.run(
    EchoApp.new,
    Host: '0.0.0.0', Port: Integer(ENV.fetch('PORT', '8080')),
    Logger: WEBrick::Log.new(File::NULL),
    AccessLog: []
  )
end
