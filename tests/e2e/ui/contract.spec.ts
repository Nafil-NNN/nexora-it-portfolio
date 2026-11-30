// The frontend's idea of the API against the running API's own description. No database: the
// description is made from the code. Request bodies are not described and are not covered.

import { expect, test } from '@playwright/test'
import { CONTRACT, type Shape } from '../../../frontend/src/api/contract'

interface Schema {
  $ref?: string
  anyOf?: Schema[]
  items?: Schema
  properties?: Record<string, Schema>
  type?: string
}

interface Description {
  paths: Record<string, Record<string, { responses: Record<string, { content?: Record<string, { schema: Schema }> }> }>>
  components: { schemas: Record<string, Schema> }
}

/** The fields of an answer, following references, lists and "or null". */
function shapeOf(schema: Schema, all: Description['components']['schemas']): Shape | true {
  if (schema.$ref) return shapeOf(all[schema.$ref.split('/').pop()!], all)
  if (schema.items) return shapeOf(schema.items, all)
  const choice = schema.anyOf?.find((option) => option.type !== 'null')
  if (choice) return shapeOf(choice, all)
  if (!schema.properties) return true
  return Object.fromEntries(Object.entries(schema.properties).map(([name, field]) => [name, shapeOf(field, all)]))
}

test('operations and answer fields match the API', async ({ request }) => {
  const description: Description = await (await request.get('http://127.0.0.1:8000/openapi.json')).json()

  const offered = Object.entries(description.paths).flatMap(([path, methods]) =>
    Object.keys(methods).map((method) => `${method} ${path}`),
  )
  expect(offered.sort()).toEqual(CONTRACT.map((entry) => `${entry.method} ${entry.path}`).sort())

  for (const { method, path, answer } of CONTRACT) {
    const responses = description.paths[path][method].responses
    const success = Object.keys(responses).find((status) => status.startsWith('2'))!
    const schema = responses[success].content?.['application/json']?.schema
    const found = schema ? shapeOf(schema, description.components.schemas) : null
    expect(found === true ? null : found, `${method} ${path}`).toEqual(answer)
  }
})
