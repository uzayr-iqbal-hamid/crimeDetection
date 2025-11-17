import { NextResponse } from 'next/server';

const API_BASE_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:8000';

export async function GET(
  request: Request,
  { params }: { params: { cameraId: string } }
) {
  try {
    const { cameraId } = params;
    
    // Get token from query parameter (for img tag) or Authorization header
    const { searchParams } = new URL(request.url);
    const token = searchParams.get('token') || '';
    
    console.log(`Proxying feed request for camera ${cameraId} with token: ${token ? 'provided' : 'missing'}`);
    
    const response = await fetch(`${API_BASE_URL}/live/feed/${cameraId}?token=${token}`, {
      headers: {
        // Don't need Authorization header since token is in query
      },
    });

    if (!response.ok) {
      const errorData = await response.json().catch(() => ({}));
      console.error(`Backend feed error: ${response.status} - ${JSON.stringify(errorData)}`);
      return NextResponse.json(
        { error: errorData.detail || 'Failed to get live feed' },
        { status: response.status }
      );
    }

    // Check if the response is a stream
    const contentType = response.headers.get('Content-Type') || '';
    if (contentType.includes('multipart/x-mixed-replace')) {
      // Handle streaming response
      const reader = response.body?.getReader();
      if (!reader) {
        return NextResponse.json(
          { error: 'No response body from backend' },
          { status: 500 }
        );
      }

      const stream = new ReadableStream({
        async start(controller) {
          try {
            while (true) {
              const { done, value } = await reader.read();
              if (done) break;
              controller.enqueue(value);
            }
          } catch (error) {
            console.error('Stream error:', error);
            controller.error(error);
          } finally {
            reader.releaseLock();
          }
        }
      });

      return new Response(stream, {
        headers: {
          'Content-Type': contentType,
          'Cache-Control': 'no-cache',
          'Connection': 'keep-alive',
          'Access-Control-Allow-Origin': '*',
        },
      });
    } else {
      // Handle non-streaming response
      const data = await response.json().catch(() => ({}));
      return NextResponse.json(data);
    }
  } catch (error) {
    console.error('Proxy error in /api/proxy/live/feed/[cameraId]:', error);
    return NextResponse.json(
      { error: 'Failed to connect to the server' },
      { status: 500 }
    );
  }
}
